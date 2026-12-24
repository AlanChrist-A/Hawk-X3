/*
 * PaymentOutcome.java - the result of POST /v1/payments.
 *
 * replayed = true means "this Idempotency-Key was already used with the same body, so nothing
 * new happened; here is the payment as it is now". The API shows it as the Idempotent-Replayed header.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.PaymentState;

public record PaymentOutcome(PaymentView payment, boolean replayed) {

    /**
     * The HTTP status for a payment in its current state (Phase 3 decision):
     *   202 Accepted  PENDING   - the network result is not known yet; ask again later.
     *   200 OK        REVERSED  - the payment was taken back; no money left the bank.
     *   201 Created   anything else (POSTED, FAILED, REFUNDED) - the payment record exists and is final.
     */
    public int httpStatus() {
        return httpStatus(payment.state());
    }

    /** Same mapping, for code that only has the state. */
    public static int httpStatus(PaymentState state) {
        return switch (state) {
            case PENDING -> 202;
            case REVERSED -> 200;
            case POSTED, FAILED, REFUNDED -> 201;
        };
    }
}
