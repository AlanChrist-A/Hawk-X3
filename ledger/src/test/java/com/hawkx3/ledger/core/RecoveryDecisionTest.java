/*
 * RecoveryDecisionTest.java - every row of the "resolve an unknown result" table (ARCHITECTURE.md 5.5).
 *
 * Pure Java: no database, no switch. These are the judgements that decide whether a customer
 * gets money back, so each one is pinned down here.
 */
package com.hawkx3.ledger.core;

import com.hawkx3.ledger.core.RecoveryDecision.Action;
import com.hawkx3.ledger.core.RecoveryDecision.SwitchStatus;
import com.hawkx3.ledger.core.RecoveryDecision.VoidResult;
import org.junit.jupiter.api.Test;

import java.time.Duration;

import static org.assertj.core.api.Assertions.assertThat;

class RecoveryDecisionTest {

    private static final Duration WINDOW = Duration.ofSeconds(60); // The safe window before a VOID.
    private static final Duration YOUNG = Duration.ofSeconds(5); // Inside the window.
    private static final Duration OLD = Duration.ofSeconds(61); // Past the window.

    @Test
    void successIsAlwaysPostedNeverReversed() {
        // For this answer from the network, this is the only right decision.
        assertThat(RecoveryDecision.decide(SwitchStatus.SUCCESS, YOUNG, WINDOW)).isEqualTo(Action.POST);
        assertThat(RecoveryDecision.decide(SwitchStatus.SUCCESS, OLD, WINDOW)).isEqualTo(Action.POST);
    }

    @Test
    void finalNoFromTheNetworkIsReversed() {
        // For this answer from the network, this is the only right decision.
        assertThat(RecoveryDecision.decide(SwitchStatus.FAILED, YOUNG, WINDOW)).isEqualTo(Action.REVERSE);
        assertThat(RecoveryDecision.decide(SwitchStatus.VOIDED, YOUNG, WINDOW)).isEqualTo(Action.REVERSE);
    }

    @Test
    void notFoundIsNotAFailure() {
        // Too early: the request may still be travelling. Reversing now could refund money that later moves.
        assertThat(RecoveryDecision.decide(SwitchStatus.NOT_FOUND, YOUNG, WINDOW)).isEqualTo(Action.WAIT);
        // Past the window: block the RRN first, never reverse straight away.
        assertThat(RecoveryDecision.decide(SwitchStatus.NOT_FOUND, OLD, WINDOW)).isEqualTo(Action.VOID);
        assertThat(RecoveryDecision.decide(SwitchStatus.NOT_FOUND, WINDOW, WINDOW)).isEqualTo(Action.VOID); // Exactly at the edge.
    }

    @Test
    void noAnswerMeansWaitEvenWhenOld() {
        // For this answer from the network, this is the only right decision.
        assertThat(RecoveryDecision.decide(SwitchStatus.UNREACHABLE, YOUNG, WINDOW)).isEqualTo(Action.WAIT);
        assertThat(RecoveryDecision.decide(SwitchStatus.UNREACHABLE, Duration.ofDays(2), WINDOW)).isEqualTo(Action.WAIT);
    }

    @Test
    void theVoidAnswerIsFinal() {
        // For this answer from the network, this is the only right decision.
        assertThat(RecoveryDecision.afterVoid(VoidResult.VOIDED)).isEqualTo(Action.REVERSE);
        assertThat(RecoveryDecision.afterVoid(VoidResult.ALREADY_FAILED)).isEqualTo(Action.REVERSE);
        assertThat(RecoveryDecision.afterVoid(VoidResult.ALREADY_SUCCESS)).isEqualTo(Action.POST); // It landed first.
    }
}
