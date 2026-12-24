/*
 * LedgerApiTest.java - calls the HTTP API the way a client would (via MockMvc, no real port).
 *
 * What it proves: the endpoints from ARCHITECTURE.md section 7 for Phase 2 work, and the
 *   idempotency rules from section 5.6 come back with the right HTTP status codes:
 *     new key -> 201, same key + same body -> same response again (marked as a replay),
 *     same key + different body -> 422, missing key -> 400.
 */
package com.hawkx3.ledger.api;

import com.hawkx3.ledger.LedgerSpringTest;
import com.jayway.jsonpath.JsonPath; // Reads one value out of a JSON string.
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc; // Sends fake HTTP requests to our controllers.

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class LedgerApiTest {

    @Autowired MockMvc http;

    /** POST /v1/accounts and return the new account id. */
    private String openAccount(long openingPaise) throws Exception {
        String body = http.perform(post("/v1/accounts").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"name\":\"Test Person\",\"kind\":\"CUSTOMER\",\"openingDepositPaise\":" + openingPaise + "}"))
                // 201 = something new was made.
                .andExpect(status().isCreated())
                // Look into the JSON answer: this field must have exactly this value.
                .andExpect(jsonPath("$.balancePaise").value(openingPaise))
                // Keep the text of the answer for the next steps.
                .andReturn().getResponse().getContentAsString();
        return JsonPath.read(body, "$.id");
    }

    private static String payment(String from, String to, long paise) {
        return "{\"type\":\"ON_US\",\"fromAccount\":\"" + from + "\",\"toAccount\":\"" + to + "\",\"amountPaise\":" + paise + "}";
    }

    private org.springframework.test.web.servlet.ResultActions debitBlock(String account, String blocked) throws Exception {
        return http.perform(post("/internal/risk/debit-block").contentType(MediaType.APPLICATION_JSON)
                .content("{\"accountId\":\"" + account + "\",\"blocked\":" + blocked + "}"));
    }

    /** Phase 12: a debit block stops money going out, not coming in, can be repeated and can be undone. */
    @Test
    void debitBlockStopsOnlyOutgoingMoneyAndIsReversible() throws Exception {
        // A new customer with this many paise.
        String mule = openAccount(50_000);
        String other = openAccount(50_000);
        for (int i = 0; i < 2; i++) { // Twice: a retry must be harmless.
            debitBlock(mule, "true").andExpect(status().isOk()).andExpect(jsonPath("$.status").value("DEBIT_BLOCKED"))
                    .andExpect(jsonPath("$.balancePaise").value(50_000)); // The block itself moves no money.
        }
        http.perform(post("/v1/payments").header("Idempotency-Key", "risk-out").contentType(MediaType.APPLICATION_JSON)
                .content(payment(mule, other, 1_000))).andExpect(jsonPath("$.state").value("FAILED"))
                // Look into the JSON answer: this field must have exactly this value.
                .andExpect(jsonPath("$.failureReason").value("SENDER_NOT_ACTIVE"));
        http.perform(post("/v1/payments").header("Idempotency-Key", "risk-in").contentType(MediaType.APPLICATION_JSON)
                .content(payment(other, mule, 1_000))).andExpect(jsonPath("$.state").value("POSTED"));
        // 200 = it worked.
        debitBlock(mule, "false").andExpect(status().isOk()).andExpect(jsonPath("$.status").value("ACTIVE"));
        http.perform(post("/v1/payments").header("Idempotency-Key", "risk-out-2").contentType(MediaType.APPLICATION_JSON)
                .content(payment(mule, other, 1_000))).andExpect(jsonPath("$.state").value("POSTED"));
        // Nobody can block the bank's own system accounts, and a missing "blocked" is an error, not an unblock.
        debitBlock("00000000-0000-0000-0000-000000005100", "true").andExpect(status().is(422));
        // 400 = the request itself is wrong.
        debitBlock(mule, "null").andExpect(status().isBadRequest());
    }

    @Test
    void fullOnUsFlow() throws Exception {
        // A new customer with this many paise.
        String a = openAccount(50_000);
        String b = openAccount(0);

        String created = http.perform(post("/v1/payments").header("Idempotency-Key", "api-flow-1")
                        .contentType(MediaType.APPLICATION_JSON).content(payment(a, b, 12_550)))
                // 201 = something new was made.
                .andExpect(status().isCreated())
                .andExpect(header().doesNotExist("Idempotent-Replayed"))
                // Look into the JSON answer: this field must have exactly this value.
                .andExpect(jsonPath("$.state").value("POSTED"))
                // Keep the text of the answer for the next steps.
                .andReturn().getResponse().getContentAsString();
        String paymentId = JsonPath.read(created, "$.id");

        // Retry with the same key and body: same payment, marked as a replay, no second charge.
        http.perform(post("/v1/payments").header("Idempotency-Key", "api-flow-1")
                        .contentType(MediaType.APPLICATION_JSON).content(payment(a, b, 12_550)))
                .andExpect(status().isCreated())
                .andExpect(header().string("Idempotent-Replayed", "true"))
                .andExpect(jsonPath("$.id").value(paymentId));

        // 200 = it worked.
        http.perform(get("/v1/accounts/" + a)).andExpect(status().isOk())
                .andExpect(jsonPath("$.balancePaise").value(37_450));

        http.perform(get("/v1/payments/" + paymentId)).andExpect(status().isOk())
                .andExpect(jsonPath("$.journals[0].kind").value("ON_US"));

        http.perform(get("/v1/accounts/" + a + "/statement")).andExpect(status().isOk())
                .andExpect(jsonPath("$[0].seq").value(1)) // Opening deposit first...
                .andExpect(jsonPath("$[0].balanceAfter").value(50_000))
                .andExpect(jsonPath("$[1].seq").value(2)) // ...then the payment.
                .andExpect(jsonPath("$[1].side").value("D"))
                .andExpect(jsonPath("$[1].balanceAfter").value(37_450));
    }

    @Test
    void idempotencyErrors() throws Exception {
        // A new customer with this many paise.
        String a = openAccount(10_000);
        String b = openAccount(0);
        http.perform(post("/v1/payments").header("Idempotency-Key", "api-err-1")
                // 201 = something new was made.
                .contentType(MediaType.APPLICATION_JSON).content(payment(a, b, 100))).andExpect(status().isCreated());
        // Same key, different amount: a caller bug.
        http.perform(post("/v1/payments").header("Idempotency-Key", "api-err-1")
                        .contentType(MediaType.APPLICATION_JSON).content(payment(a, b, 200)))
                .andExpect(status().is(422)) // 422 = Unprocessable Content
                .andExpect(jsonPath("$.error").value("IDEMPOTENCY_KEY_REUSED"));
        // No key at all.
        http.perform(post("/v1/payments").contentType(MediaType.APPLICATION_JSON).content(payment(a, b, 100)))
                // 400 = the request itself is wrong.
                .andExpect(status().isBadRequest());
    }

    @Test
    void outwardPaymentAndRefundsOverHttp() throws Exception {
        // A new customer with this many paise.
        String a = openAccount(50_000);
        String b = openAccount(0);
        // Outward: to someone at another bank (payeeVpa, no toAccount). The real test switch says SUCCESS.
        String outward = "{\"type\":\"OUTWARD\",\"fromAccount\":\"" + a + "\",\"amountPaise\":2500,\"payeeVpa\":\"priya@otherbank\"}";
        String out = http.perform(post("/v1/payments").header("Idempotency-Key", "api-out-1")
                        .contentType(MediaType.APPLICATION_JSON).content(outward))
                // 201 = something new was made.
                .andExpect(status().isCreated())
                // Look into the JSON answer: this field must have exactly this value.
                .andExpect(jsonPath("$.state").value("POSTED"))
                .andExpect(jsonPath("$.rrn").exists())
                // Keep the text of the answer for the next steps.
                .andReturn().getResponse().getContentAsString();
        String outId = JsonPath.read(out, "$.id");
        // Our refund endpoint refuses outward payments: the other bank refunds those.
        http.perform(post("/v1/payments/" + outId + "/refund"))
                // 422 = we understand the request, but the rules forbid it.
                .andExpect(status().is(422))
                .andExpect(jsonPath("$.error").value("REFUND_NOT_ALLOWED"));
        // On-us refund: 200 and REFUNDED, twice in a row (safe to repeat).
        String paid = http.perform(post("/v1/payments").header("Idempotency-Key", "api-out-2")
                        .contentType(MediaType.APPLICATION_JSON).content(payment(a, b, 1_000)))
                .andExpect(status().isCreated()).andReturn().getResponse().getContentAsString();
        String paidId = JsonPath.read(paid, "$.id");
        for (int i = 0; i < 2; i++) {
            http.perform(post("/v1/payments/" + paidId + "/refund"))
                    // 200 = it worked.
                    .andExpect(status().isOk())
                    .andExpect(jsonPath("$.state").value("REFUNDED"));
        }
        // INWARD cannot be created through the public API; it only arrives from the switch.
        http.perform(post("/v1/payments").header("Idempotency-Key", "api-out-3").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"type\":\"INWARD\",\"toAccount\":\"" + b + "\",\"amountPaise\":100}"))
                .andExpect(status().is(422))
                .andExpect(jsonPath("$.error").value("UNSUPPORTED_PAYMENT_TYPE"));
        // 404 = there is no such thing.
        http.perform(post("/v1/payments/00000000-0000-0000-0000-00000000abcd/refund")).andExpect(status().isNotFound());
    }

    @Test
    void badRequests() throws Exception {
        // A new customer with this many paise.
        String a = openAccount(10_000);
        http.perform(post("/v1/payments").header("Idempotency-Key", "api-bad-1") // Unknown receiver.
                        .contentType(MediaType.APPLICATION_JSON).content(payment(a, "00000000-0000-0000-0000-00000000abcd", 100)))
                .andExpect(status().is(422)) // 422 = Unprocessable Content
                .andExpect(jsonPath("$.error").value("UNKNOWN_ACCOUNT"));
        http.perform(post("/v1/payments").header("Idempotency-Key", "api-bad-2") // Zero amount (H3).
                        .contentType(MediaType.APPLICATION_JSON).content(payment(a, a, 0)))
                // 400 = the request itself is wrong.
                .andExpect(status().isBadRequest());
        // 404 = there is no such thing.
        http.perform(get("/v1/accounts/00000000-0000-0000-0000-00000000abcd")).andExpect(status().isNotFound());
        http.perform(post("/v1/accounts").contentType(MediaType.APPLICATION_JSON) // Clients cannot create system accounts.
                        .content("{\"name\":\"x\",\"kind\":\"SYSTEM\",\"openingDepositPaise\":0}"))
                .andExpect(status().isBadRequest());
    }
}
