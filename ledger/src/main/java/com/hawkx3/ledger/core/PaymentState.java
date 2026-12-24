/*
 * PaymentState.java - the payment state machine (ARCHITECTURE.md section 5.4).
 *
 * What this file does: lists every state a payment can be in, and which moves between
 *   them are allowed. This is rule H8 on the Java side.
 * Why it exists: a payment must never jump to an impossible state, such as from
 *   REVERSED back to POSTED, because that would move money twice.
 * Who uses it: from Phase 2, the payment service checks canMoveTo() before every
 *   state update, and the database update is conditional on the old state.
 * Safe to change: only together with ARCHITECTURE.md 5.4 and PaymentStateTest.
 *
 *            +-----------> POSTED -------> REFUNDED (final)
 *            |               ^
 *   (new) ---+-> PENDING ----+
 *            |       |
 *            |       +-------> REVERSED (final)
 *            +-----------> FAILED (final, no money moved)
 */
package com.hawkx3.ledger.core;

import java.util.Set; // An unordered group with no duplicates.

// enum = a fixed list of allowed values. A payment can be in one of these states and nothing else.
public enum PaymentState {
    PENDING, // Sender debited, network result not known yet.
    POSTED, // Payment succeeded.
    FAILED, // Rejected before any money moved. Final.
    REVERSED, // A pending payment was undone with a mirror journal. Final.
    REFUNDED; // A successful payment was returned with a new refund journal. Final.

    /** True if a brand-new payment may be saved in this state. */
    public static boolean validStart(PaymentState state) {
        return state == PENDING || state == POSTED || state == FAILED; // REVERSED/REFUNDED need an earlier payment.
    }

    /** The states this state is allowed to move to next. */
    public Set<PaymentState> next() {
        return switch (this) { // A switch expression must cover every value, so a new state cannot be forgotten.
            case PENDING -> Set.of(POSTED, REVERSED); // CAREFUL: not FAILED. Money already moved, so undo = REVERSED.
            case POSTED -> Set.of(REFUNDED); // A finished payment can only be refunded.
            case FAILED, REVERSED, REFUNDED -> Set.of(); // Final states: no moves at all.
        };
    }

    /** True if moving from this state to {@code target} is allowed. */
    public boolean canMoveTo(PaymentState target) {
        // Is the wanted state in the list of allowed next states?
        return next().contains(target);
    }

    /** True if nothing can ever happen to this payment again. */
    public boolean isFinal() {
        // No next state means the payment is finished for good.
        return next().isEmpty();
    }
}
