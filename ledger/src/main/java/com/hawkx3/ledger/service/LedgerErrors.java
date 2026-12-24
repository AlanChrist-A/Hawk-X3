/*
 * LedgerErrors.java - the business errors the service can raise, kept in one place.
 *
 * What this file does: names each "the caller asked for something we must refuse" case.
 * Who uses it: services throw these; api/ApiErrorHandler turns each into an HTTP status:
 *   UnknownAccount -> 422, KeyReused -> 422, UnsupportedType -> 422, RefundNotAllowed -> 422,
 *   UnknownPayment -> 404, KeyInProgress -> 409, TryLater -> 503.
 *   Plain IllegalArgumentException (bad input, e.g. zero amount) -> 400.
 * Safe to change: add new error types here and map them in ApiErrorHandler.
 */
package com.hawkx3.ledger.service;

import java.util.UUID;

// All expected errors in one file. Each has its own type, so ApiErrorHandler can give each its own HTTP code.
public final class LedgerErrors {
    private LedgerErrors() {} // Only a holder for the classes below.

    /** The account does not exist, or is a system account that customers cannot pay. */
    public static final class UnknownAccount extends RuntimeException {
        // super(...) passes the message to Java's normal error class.
        public UnknownAccount(UUID id) { super("Unknown customer or merchant account: " + id); }
    }

    /** No payment has this id. */
    public static final class UnknownPayment extends RuntimeException {
        public UnknownPayment(UUID id) { super("Unknown payment: " + id); }
    }

    /** The same Idempotency-Key was sent with a DIFFERENT request. This is a caller bug (ARCHITECTURE.md 5.6). */
    public static final class KeyReused extends RuntimeException {
        public KeyReused(String key) { super("Idempotency-Key '" + key + "' was already used for a different request"); }
    }

    /** The first request with this key is still running. The caller should retry shortly. */
    public static final class KeyInProgress extends RuntimeException {
        public KeyInProgress(String key) { super("A request with Idempotency-Key '" + key + "' is still in progress"); }
    }

    /** A payment type this API does not accept (INWARD arrives only from the switch). */
    public static final class UnsupportedType extends RuntimeException {
        public UnsupportedType(String type) { super("Payment type '" + type + "' is not accepted here; use ON_US or OUTWARD"); }
    }

    /** This payment cannot be refunded (wrong type, wrong state, or not enough money). */
    public static final class RefundNotAllowed extends RuntimeException {
        public RefundNotAllowed(String why) { super("Refund not allowed: " + why); }
    }

    /**
     * Phase 5: the request clashes with something already recorded, e.g. a different file for a
     * cycle that is already settled, or an adjustment reference reused with other values.
     */
    public static final class Conflict extends RuntimeException {
        public Conflict(String why) { super(why); }
    }

    /** We cannot answer safely right now; the caller (usually the switch) should try again later. */
    public static final class TryLater extends RuntimeException {
        public TryLater(String why) { super(why); }
    }
}
