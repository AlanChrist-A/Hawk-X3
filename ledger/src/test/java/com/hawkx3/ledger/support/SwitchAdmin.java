/*
 * SwitchAdmin.java - lets tests control the UPI switch and read its TRUTH.
 *
 * What this file does: small wrappers around the switch's admin endpoints:
 *   faults(...)  turn a failure on for the next payments (DECLINE, DROP, LATE ...)
 *   inward(...)  someone at another bank pays a Hawk account
 *   refund(...)  the other bank refunds one of our outward payments
 *   truth()      everything the network really knows
 * Why only tests (and later `hawk prove`) may use this: the ledger itself must never read
 *   the truth, or the tests would prove nothing.
 */
package com.hawkx3.ledger.support;

import org.springframework.web.client.RestClient;

import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;

public class SwitchAdmin {

    private final RestClient http; // Plain HTTP client to the switch container.

    public SwitchAdmin(String baseUrl) {
        this.http = RestClient.builder().baseUrl(baseUrl).build();
    }

    /** Applies a fault rule to the next {@code count} payments (-1 = all until changed). */
    public void faults(String mode, int count, int delayMs, boolean statusDown) {
        http.post().uri("/sim/admin/faults")
                .body(Map.of("mode", mode, "count", count, "delay_ms", delayMs, "status_down", statusDown))
                .retrieve().toBodilessEntity();
    }

    /** Back to normal: every payment succeeds at once. */
    public void clearFaults() {
        faults("NONE", 0, 0, false);
    }

    /** An inward payment to a Hawk account. Returns its RRN. */
    public String inward(UUID toAccount, long amountPaise) {
        Map<?, ?> reply = http.post().uri("/sim/admin/inward")
                .body(Map.of("to_account", toAccount.toString(), "amount_paise", amountPaise))
                .retrieve().body(Map.class);
        return (String) reply.get("rrn");
    }

    /** The other bank refunds an outward payment. Returns the refund's own RRN. */
    public String refund(String originalRrn) {
        Map<?, ?> reply = http.post().uri("/sim/admin/refund")
                .body(Map.of("original_rrn", originalRrn))
                .retrieve().body(Map.class);
        return (String) reply.get("rrn");
    }

    /** Every row of truth. */
    @SuppressWarnings("unchecked") // JSON arrives as plain maps.
    public List<Map<String, Object>> truth() {
        return http.get().uri("/sim/admin/truth").retrieve().body(List.class);
    }

    /** The truth row for one RRN, or empty if the network never saw it. */
    public Optional<Map<String, Object>> truthOf(String rrn) {
        return truth().stream().filter(r -> rrn.equals(r.get("rrn"))).findFirst();
    }

    /** Waits until the switch has delivered an inward payment and got Hawk's final answer. */
    public String awaitDelivered(String rrn, Duration timeout) throws InterruptedException {
        Instant end = Instant.now().plus(timeout);
        while (Instant.now().isBefore(end)) {
            String status = (String) truthOf(rrn).orElseThrow().get("status");
            if (!"DELIVERING".equals(status)) return status; // SUCCESS or FAILED.
            Thread.sleep(100); // The switch retries every 0.3 s.
        }
        throw new AssertionError("inward " + rrn + " was not delivered within " + timeout);
    }
}
