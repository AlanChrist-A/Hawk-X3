/*
 * RecoveryDecision.java - what recovery does with a PENDING outward payment (ARCHITECTURE.md 5.5).
 *
 * What this file does: one pure function. Given what the switch said about an RRN and how
 *   old the payment is, it returns POST, REVERSE, VOID or WAIT.
 * Why it exists: this is the most important judgement in Phase 3. A wrong answer either
 *   loses the customer's money (reverse a payment that really went through) or pays twice.
 *   Keeping it pure (no database, no HTTP) makes it easy to read and test every case.
 * Who uses it: service/RecoveryWorker.
 * Safe to change: only together with ARCHITECTURE.md 5.5 and RecoveryDecisionTest.
 *
 *   switch says     -> decision
 *   SUCCESS         -> POST     (the money moved on the network)
 *   FAILED / VOIDED -> REVERSE  (the network will never move it; give the money back)
 *   NOT_FOUND young -> WAIT     (the request may still be travelling)
 *   NOT_FOUND old   -> VOID     (block the RRN forever, then decide from the VOID answer)
 *   no answer       -> WAIT     (never guess; try again later)
 */
package com.hawkx3.ledger.core;

import java.time.Duration; // A length of time, e.g. 60 seconds.

// Pure logic: no database, no network, no clock. That makes every case easy to test.
public final class RecoveryDecision {
    private RecoveryDecision() {} // Holder for static methods only.

    /** What the switch answered to a status inquiry. UNREACHABLE = no answer (timeout, error). */
    public enum SwitchStatus { SUCCESS, FAILED, VOIDED, NOT_FOUND, UNREACHABLE }

    /** What recovery should do next. */
    public enum Action { POST, REVERSE, VOID, WAIT }

    /**
     * @param status   the switch's answer about this RRN
     * @param age      how long ago the payment was created (database clock)
     * @param voidAfter the "safe window": only VOID once a lost request can no longer be travelling
     */
    public static Action decide(SwitchStatus status, Duration age, Duration voidAfter) {
        return switch (status) { // Must cover every value, so a new status cannot be forgotten.
            case SUCCESS -> Action.POST; // CAREFUL: the money left on the network. Reversing now would create money.
            case FAILED, VOIDED -> Action.REVERSE; // Final "no" from the network: return the money to the sender.
            // CAREFUL: NOT_FOUND is NOT a failure. Too early, and a late copy could still land after we
            // refunded the customer. After the safe window we VOID first, so a late copy is refused forever.
            case NOT_FOUND -> age.compareTo(voidAfter) >= 0 ? Action.VOID : Action.WAIT;
            case UNREACHABLE -> Action.WAIT; // Unknown stays PENDING. Guessing is how banks lose money.
        };
    }

    /** What the switch answered to a VOID. */
    public enum VoidResult { VOIDED, ALREADY_SUCCESS, ALREADY_FAILED }

    /** After a VOID, the RRN's fate is final, so POST or REVERSE is always known. */
    public static Action afterVoid(VoidResult result) {
        // The answer to our VOID (cancel) request decides how the payment ends.
        return switch (result) {
            case VOIDED, ALREADY_FAILED -> Action.REVERSE; // Blocked, or it failed: no money moved on the network.
            case ALREADY_SUCCESS -> Action.POST; // It landed before our VOID: the money moved.
        };
    }
}
