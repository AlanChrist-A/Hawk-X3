/*
 * PaymentOutcome.java - the result of POST /v1/payments.
 *
 * replayed = true means "this Idempotency-Key was already used with the same body, so nothing
 * new happened; here is the payment as it is now". The API shows it as the Idempotent-Replayed header.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.PaymentState;

// replayed = true means this request was a repeat and nothing new happened.
public record PaymentOutcome(PaymentView payment, boolean replayed) {

    /**
     * The HTTP status for a payment in its current state (Phase 3 decision):
     *   202 Accepted  PENDING   - the network result is not known yet; ask again later.
     *   200 OK        REVERSED  - the payment was taken back; no money left the bank.
     *   201 Created   anything else (POSTED, FAILED, REFUNDED) - the payment record exists and is final.
     */
    public int httpStatus() {
        // The code depends only on the payment's state.
        return httpStatus(payment.state());
    }

    /** Same mapping, for code that only has the state. */
    public static int httpStatus(PaymentState state) {
        // A switch over an enum: the compiler complains if a state is forgotten.
        return switch (state) {
            // 202 Accepted = we took it, but it is not finished yet.
            case PENDING -> 202;
            // 200 OK = finished: the money went back to the customer.
            case REVERSED -> 200;
            // 201 Created = a payment was recorded. FAILED is also a result, not a server error.
            case POSTED, FAILED, REFUNDED -> 201;
        };
    }
}
