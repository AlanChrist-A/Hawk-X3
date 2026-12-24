/*
 * IdempotencyGate.java - the Idempotency-Key rules, shared by on-us and outward payments
 * (ARCHITECTURE.md 5.6).
 *
 * What this file does, for one request:
 *   new key                          -> "go ahead" (the caller does the work)
 *   same key, same body, finished    -> replay: the payment's CURRENT state
 *   same key, same body, in progress -> KeyInProgress (409 + Retry-After)
 *   same key, DIFFERENT body         -> KeyReused (422, a caller bug)
 * Why a replay shows the CURRENT state (Phase 3 decision): an outward payment can be PENDING
 *   on the first answer. A retry later should show POSTED or REVERSED, not a stale PENDING.
 * CAREFUL: call claimOrReplay INSIDE the same transaction that does the work. If that
 *   transaction rolls back, the key claim rolls back too, and the caller can safely retry.
 * Who uses it: PaymentService (on-us) and OutwardPaymentService.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.repository.PaymentRepository;
import com.hawkx3.ledger.repository.PaymentRepository.KeyRecord;
import org.springframework.stereotype.Component;
import tools.jackson.databind.json.JsonMapper; // Jackson 3: turns records into JSON.

import java.util.Optional;

// @Component = Spring makes one object of this class at startup and gives it to whoever needs it.
@Component
public class IdempotencyGate {

    private final PaymentRepository paymentsDb; // The idempotency_keys table.
    private final PaymentViews views; // Reads the payment for a replay.
    private final JsonMapper json; // Saves the first answer as JSON (audit copy).

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public IdempotencyGate(PaymentRepository paymentsDb, PaymentViews views, JsonMapper json) {
        // Keep them in fields, so the methods below can use them.
        this.paymentsDb = paymentsDb;
        this.views = views;
        this.json = json;
    }

    /** Checks the header itself. Bad keys are a client error (400) and are never saved. */
    public static void checkKey(String key) {
        // An empty key would make unrelated payments look like repeats of each other.
        if (key == null || key.isBlank() || key.length() > 200) {
            // Becomes HTTP 400.
            throw new IllegalArgumentException("Idempotency-Key must be 1-200 characters");
        }
    }

    /**
     * Claims the key for this request, or returns the replay.
     * @return empty = this request won the key and must do the work; present = a replay.
     */
    public Optional<PaymentOutcome> claimOrReplay(String key, String requestHash) {
        // CAREFUL: H4. INSERT ... ON CONFLICT DO NOTHING lets Postgres pick exactly ONE winner.
        if (paymentsDb.claimKey(key, requestHash)) return Optional.empty(); // We won: go ahead.
        KeyRecord saved = paymentsDb.findKey(key).orElseThrow(); // Someone already has it.
        if (!saved.requestHash().equals(requestHash)) throw new LedgerErrors.KeyReused(key); // Different body: caller bug.
        if (saved.paymentId() == null) throw new LedgerErrors.KeyInProgress(key); // First request not finished.
        PaymentView now = views.find(saved.paymentId()).orElseThrow(); // The payment as it is NOW.
        // true = a replay: nothing new was done; we show the payment as it is NOW.
        return Optional.of(new PaymentOutcome(now, true));
    }

    /** Links the key to its payment and saves the first answer. Same transaction as the work. */
    public void complete(String key, PaymentView view, int httpStatus) {
        // Store the first answer as JSON next to the key.
        paymentsDb.completeKey(key, view.id(), httpStatus, json.writeValueAsString(view));
    }
}
