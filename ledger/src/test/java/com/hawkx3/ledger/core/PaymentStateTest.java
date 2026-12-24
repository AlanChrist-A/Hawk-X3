/*
 * PaymentStateTest.java - checks the payment state machine (the allowed moves between states).
 *
 * What it proves: only the moves drawn in ARCHITECTURE.md section 5.4 are allowed,
 *   and final states can never change again.
 */
package com.hawkx3.ledger.core;

import org.junit.jupiter.api.Test;

import static com.hawkx3.ledger.core.PaymentState.*; // Lets us write PENDING instead of PaymentState.PENDING.
import static org.assertj.core.api.Assertions.assertThat;

class PaymentStateTest {

    @Test
    void newPaymentsStartPendingPostedOrFailed() {
        assertThat(PaymentState.validStart(PENDING)).isTrue(); // Outward: debited, waiting for the network.
        assertThat(PaymentState.validStart(POSTED)).isTrue(); // On-us and inward finish in one step.
        assertThat(PaymentState.validStart(FAILED)).isTrue(); // Rejected before any money moved.
        assertThat(PaymentState.validStart(REVERSED)).isFalse(); // Nothing to reverse yet.
        assertThat(PaymentState.validStart(REFUNDED)).isFalse(); // Nothing to refund yet.
    }

    @Test
    void allowedMoves() {
        assertThat(PENDING.canMoveTo(POSTED)).isTrue(); // Network said success.
        assertThat(PENDING.canMoveTo(REVERSED)).isTrue(); // Network said failure, or VOID worked.
        assertThat(POSTED.canMoveTo(REFUNDED)).isTrue(); // A successful payment was returned.
    }

    @Test
    void forbiddenMoves() {
        assertThat(PENDING.canMoveTo(FAILED)).isFalse(); // CAREFUL: money already moved, so it must be REVERSED, not FAILED.
        assertThat(POSTED.canMoveTo(REVERSED)).isFalse(); // A finished payment is undone by a refund, not a reversal.
        assertThat(POSTED.canMoveTo(PENDING)).isFalse(); // No going backwards.
        assertThat(PENDING.canMoveTo(PENDING)).isFalse(); // Staying put is not a move.
    }

    @Test
    void finalStatesNeverChange() {
        for (PaymentState end : new PaymentState[] {FAILED, REVERSED, REFUNDED}) { // Every final state...
            assertThat(end.isFinal()).isTrue();
            for (PaymentState next : PaymentState.values()) { // ...can move to nothing.
                assertThat(end.canMoveTo(next)).as("%s -> %s", end, next).isFalse();
            }
        }
    }
}
