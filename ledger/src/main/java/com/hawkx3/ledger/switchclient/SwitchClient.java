/*
 * SwitchClient.java - the ledger's only way to talk to the UPI switch (ARCHITECTURE.md 5.3, 5.5).
 *
 * What this file does: three HTTP calls to the switch simulator:
 *   pay(rrn, ...)  send an outward payment         -> SUCCESS / FAILED / VOIDED
 *   status(rrn)    ask what happened to an RRN      -> SUCCESS / FAILED / VOIDED / NOT_FOUND
 *   voidRrn(rrn)   block an RRN forever             -> VOIDED / ALREADY_SUCCESS / ALREADY_FAILED
 * Why it exists: one small class owns the network details (URLs, timeouts, JSON names), so
 *   the payment code only sees clear answers, plus ONE kind of trouble: SwitchUnavailable.
 * CAREFUL: SwitchUnavailable means "we do not know". A timeout does NOT mean the payment
 *   failed; the money may have moved. Callers must keep the payment PENDING, never reverse it.
 * Who uses it: OutwardPaymentService (pay) and RecoveryWorker (status, voidRrn).
 * Safe to change: timeouts (CHANGE ME in application.yaml), and the base URL.
 */
package com.hawkx3.ledger.switchclient;

import com.fasterxml.jackson.annotation.JsonProperty; // Jackson 3 still keeps its annotations in this package.
import com.hawkx3.ledger.core.RecoveryDecision.SwitchStatus;
import com.hawkx3.ledger.core.RecoveryDecision.VoidResult;
import org.springframework.beans.factory.annotation.Value; // Reads a setting from application.yaml.
import org.springframework.http.client.JdkClientHttpRequestFactory; // Uses Java's built-in HttpClient.
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient; // Spring's simple, synchronous HTTP client.
import org.springframework.web.client.RestClientException; // Any HTTP problem: timeout, refused, 4xx, 5xx.

import java.net.http.HttpClient;
import java.time.Duration;
import java.util.UUID;

// @Component = Spring makes one object of this class at startup and gives it to whoever needs it.
@Component
// The only class that knows the switch's addresses. Everybody else calls pay, status or voidRrn.
public class SwitchClient {

    /** Thrown when the switch gave no usable answer. Means UNKNOWN, never "failed". */
    public static final class SwitchUnavailable extends RuntimeException {
        // One error type for timeout, refused connection and nonsense answers. All mean the same: we do not know the result.
        public SwitchUnavailable(String what, Throwable cause) { super("Switch gave no answer for " + what + ": " + cause.getMessage(), cause); }
    }

    /** What the switch said to a payment: SUCCESS, FAILED or VOIDED, plus a reason when it failed. */
    public record PayAnswer(SwitchStatus status, String reason) {}

    // ---- JSON shapes. The switch is written in Python and uses snake_case names, so we map them.
    record PayBody(String rrn,
                   @JsonProperty("payer_account") String payerAccount, // Our sender's account id.
                   @JsonProperty("payee_vpa") String payeeVpa, // The receiver at the other bank.
                   @JsonProperty("amount_paise") long amountPaise) {} // Whole paise.

    record StatusReply(String rrn, String status, String reason) {} // Reply to pay and status.

    record VoidReply(String rrn, String result) {} // Reply to VOID.

    private final RestClient http; // Configured once, reused for every call (thread-safe).

    // The address and both waiting times come from application.yaml.
    public SwitchClient(@Value("${hawk.switch.base-url}") String baseUrl,
                        @Value("${hawk.switch.connect-timeout:1s}") Duration connectTimeout,
                        @Value("${hawk.switch.read-timeout:3s}") Duration readTimeout) {
        // Java's own HTTP client does the real work.
        HttpClient jdk = HttpClient.newBuilder()
                .version(HttpClient.Version.HTTP_1_1) // Plain HTTP/1.1: the Python server does not speak HTTP/2.
                .connectTimeout(connectTimeout) // Give up if the switch cannot even be reached in time.
                // Finish building it.
                .build();
        // An adapter, so Spring's RestClient can use that client.
        var factory = new JdkClientHttpRequestFactory(jdk);
        // CAREFUL: the read timeout is how long we wait for an answer. Too long = customers wait and
        // threads pile up; too short = more payments end up PENDING and need recovery.
        factory.setReadTimeout(readTimeout);
        // All calls below start from this base address.
        this.http = RestClient.builder().baseUrl(baseUrl).requestFactory(factory).build();
    }

    /** Sends one outward payment. The switch never pays the same RRN twice, so retries are safe. */
    public PayAnswer pay(String rrn, UUID payerAccount, String payeeVpa, long amountPaise) {
        // Ask the switch to pay. The RRN makes it safe to repeat: the switch never pays one RRN twice.
        StatusReply reply = call("pay " + rrn, () -> http.post().uri("/sim/upi/pay")
                // The JSON body: reference, payer, receiver's UPI address, amount in paise.
                .body(new PayBody(rrn, payerAccount.toString(), payeeVpa, amountPaise))
                // Send it and read the JSON answer.
                .retrieve().body(StatusReply.class));
        // Turn the text into one of our known values.
        SwitchStatus status = parse(reply.status(), "pay " + rrn);
        if (status == SwitchStatus.NOT_FOUND) { // A pay reply can never be NOT_FOUND; treat it as "no answer".
            // "I do not know this payment" makes no sense right after we sent it, so treat it as no answer.
            throw new SwitchUnavailable("pay " + rrn, new IllegalStateException("unexpected NOT_FOUND"));
        }
        // SUCCESS or FAILED, with the reason if there is one.
        return new PayAnswer(status, reply.reason());
    }

    /** Status inquiry. Any trouble comes back as UNREACHABLE, so recovery simply waits. */
    public SwitchStatus status(String rrn) {
        // Asking for a status never throws: recovery calls this in a loop.
        try {
            // {rrn} is filled in safely; special characters are escaped.
            StatusReply reply = call("status " + rrn, () -> http.get().uri("/sim/upi/status/{rrn}", rrn)
                    // Send it and read the JSON answer.
                    .retrieve().body(StatusReply.class));
            // A known status.
            return parse(reply.status(), "status " + rrn);
        // No answer. The next line says so instead of throwing.
        } catch (SwitchUnavailable e) {
            return SwitchStatus.UNREACHABLE; // Unknown. Never guess.
        }
    }

    /** VOID: block this RRN forever. Throws SwitchUnavailable if there is no answer. */
    public VoidResult voidRrn(String rrn) {
        // VOID = cancel for good, unless it was already paid.
        VoidReply reply = call("void " + rrn, () -> http.post().uri("/sim/upi/void/{rrn}", rrn)
                // Send it and read the JSON answer.
                .retrieve().body(VoidReply.class));
        // Text to a known value.
        try {
            return VoidResult.valueOf(reply.result()); // VOIDED, ALREADY_SUCCESS or ALREADY_FAILED.
        } catch (IllegalArgumentException | NullPointerException e) { // Unknown word: treat as no answer.
            // An unknown word counts as no answer. Never guess with money.
            throw new SwitchUnavailable("void " + rrn, e);
        }
    }

    /** Runs one HTTP call and turns every kind of network trouble into SwitchUnavailable. */
    private static <T> T call(String what, java.util.function.Supplier<T> request) {
        // Every call goes through here, so all errors are handled in the same way.
        try {
            // Do the actual HTTP call.
            T body = request.get();
            if (body == null) throw new IllegalStateException("empty reply"); // A reply with no body is not an answer.
            // A usable answer.
            return body;
        // Timeout, refused connection, HTTP error or unreadable JSON.
        } catch (RestClientException | IllegalStateException | IllegalArgumentException e) {
            throw new SwitchUnavailable(what, e); // Timeout, connection refused, 5xx, bad JSON ...
        }
    }

    /** Text from the switch -> our enum. Anything unexpected counts as no answer. */
    private static SwitchStatus parse(String status, String what) {
        // Exact words only.
        return switch (status) {
            // The receiver has the money.
            case "SUCCESS" -> SwitchStatus.SUCCESS;
            // The network refused; no money moved.
            case "FAILED" -> SwitchStatus.FAILED;
            // Cancelled for good.
            case "VOIDED" -> SwitchStatus.VOIDED;
            // The switch has never seen this payment.
            case "NOT_FOUND" -> SwitchStatus.NOT_FOUND;
            // A new word we do not know: treat the result as unknown.
            default -> throw new SwitchUnavailable(what, new IllegalStateException("unknown status " + status));
        };
    }
}
