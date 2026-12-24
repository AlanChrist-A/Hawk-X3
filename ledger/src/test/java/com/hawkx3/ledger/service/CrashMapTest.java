/*
 * CrashMapTest.java - a crash at EVERY point of the Phase 3 crash map (ARCHITECTURE.md 5.8).
 *
 * How a "crash" works here: CrashPoints throws SimulatedCrash at the armed point. An open
 *   transaction rolls back and nothing after that point runs, exactly like a dead process.
 *   Then the test does what the real world would do next (recovery runs, the caller retries,
 *   the switch re-delivers) and checks the result.
 * What it proves (Phase 3 "Done when"): every crash recovers, and the customer's money
 *   matches the switch's truth, to the paisa. Each test ends with TruthCheck.
 *
 *   point                  left behind                 recovers by
 *   OUTWARD_IN_TX1         nothing (rolled back)       caller retries with the same key
 *   OUTWARD_AFTER_TX1      PENDING, switch never saw   NOT_FOUND -> safe window -> VOID -> REVERSED
 *   OUTWARD_AFTER_SWITCH   PENDING, switch SUCCESS     status SUCCESS -> POSTED
 *   RESOLVE_IN_TX (TX2)    PENDING (TX2 rolled back)   status -> POSTED or REVERSED
 *   OUTWARD_AFTER_TX2      finished payment            retry returns the result, no second charge
 *   RECOVERY_AFTER_VOID    PENDING, switch VOIDED      next run: status VOIDED -> REVERSED
 *   INWARD_IN_TX           nothing (rolled back)       switch delivers again -> credited once
 *   INWARD_AFTER_TX        credited, switch not told   switch delivers again -> same answer, credited once
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.core.PaymentState;
import com.hawkx3.ledger.service.CrashPoints.Point;
import com.hawkx3.ledger.service.CrashPoints.SimulatedCrash;
import com.hawkx3.ledger.support.NetworkTestBase;
import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.util.List;
import java.util.UUID;

import static com.hawkx3.ledger.support.TruthCheck.assertMatchesTruth;
import static com.hawkx3.ledger.support.TruthCheck.expectedBalance;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class CrashMapTest extends NetworkTestBase {

    private static final Duration LIMIT = Duration.ofSeconds(15);

    /** The final money check every test ends with. */
    private void assertMoneyMatchesTruth(UUID account, long opening, String... rrns) {
        // Our books and the network must tell the same story.
        assertMatchesTruth(owner.sql(), sw, List.of(rrns));
        // The balance must be exactly right.
        assertThat(balance(account)).as("balance vs switch truth").isEqualTo(expectedBalance(sw, account, opening));
    }

    @Test
    void crashInsideTx1LeavesNothingAndTheRetryWorks() {
        // A new customer for this test only.
        UUID a = customer(50_000);
        String k = key();
        // Set the trap: the program "dies" when it reaches this point.
        crash.arm(Point.OUTWARD_IN_TX1);
        // It really died there.
        assertThatThrownBy(() -> payOut(k, a, 5_000)).isInstanceOf(SimulatedCrash.class);
        long saved = owner.sql().sql("SELECT count(*) FROM payments WHERE from_account = ?").param(a).query(Long.class).single();
        assertThat(saved).isZero(); // Rolled back: no payment, no debit...
        assertThat(balance(a)).isEqualTo(50_000L);
        PaymentOutcome retry = payOut(k, a, 5_000); // ...and no key, so the same key works now.
        assertThat(retry.replayed()).isFalse();
        // Finished: the money has moved.
        assertThat(retry.payment().state()).isEqualTo(PaymentState.POSTED);
        // Our books and the network must tell the same story.
        assertMoneyMatchesTruth(a, 50_000, retry.payment().rrn());
    }

    @Test
    void crashAfterTx1BeforeTheSwitchCallIsVoidedAndReversed() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        String k = key();
        // Set the trap: the program "dies" when it reaches this point.
        crash.arm(Point.OUTWARD_AFTER_TX1);
        // It really died there.
        assertThatThrownBy(() -> payOut(k, a, 5_000)).isInstanceOf(SimulatedCrash.class);
        // Find the payment that was left behind.
        UUID id = onlyPaymentFrom(a);
        assertThat(payment(id).state()).isEqualTo(PaymentState.PENDING); // Debited, switch never called.
        assertThat(sw.truthOf(payment(id).rrn())).isEmpty();
        // Let the recovery run until the payment is finished.
        PaymentView done = recoverUntilFinal(id, LIMIT);
        assertThat(done.state()).isEqualTo(PaymentState.REVERSED); // NOT_FOUND -> wait -> VOID -> reverse.
        assertThat(sw.truthOf(done.rrn()).orElseThrow().get("status")).isEqualTo("VOIDED");
        PaymentOutcome retry = payOut(k, a, 5_000); // The caller's retry sees the final answer.
        assertThat(retry.replayed()).isTrue();
        // Taken back: the customer has the money again.
        assertThat(retry.payment().state()).isEqualTo(PaymentState.REVERSED);
        // Our books and the network must tell the same story.
        assertMoneyMatchesTruth(a, 50_000, done.rrn());
    }

    @Test
    void crashAfterTheSwitchAcceptedIsPostedByRecovery() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        // Set the trap: the program "dies" when it reaches this point.
        crash.arm(Point.OUTWARD_AFTER_SWITCH);
        // It really died there.
        assertThatThrownBy(() -> payOut(key(), a, 5_000)).isInstanceOf(SimulatedCrash.class);
        // Find the payment that was left behind.
        UUID id = onlyPaymentFrom(a);
        // Not finished yet, and it must say so.
        assertThat(payment(id).state()).isEqualTo(PaymentState.PENDING);
        assertThat(sw.truthOf(payment(id).rrn()).orElseThrow().get("status")).isEqualTo("SUCCESS"); // Money moved.
        PaymentView done = recoverUntilFinal(id, LIMIT);
        // Finished: the money has moved.
        assertThat(done.state()).isEqualTo(PaymentState.POSTED);
        // Our books and the network must tell the same story.
        assertMoneyMatchesTruth(a, 50_000, done.rrn());
    }

    @Test
    void crashAfterTheSwitchDeclinedIsReversedByRecovery() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        // Tell the network simulator to misbehave.
        sw.faults("DECLINE", 1, 0, false);
        // Set the trap: the program "dies" when it reaches this point.
        crash.arm(Point.OUTWARD_AFTER_SWITCH);
        // It really died there.
        assertThatThrownBy(() -> payOut(key(), a, 5_000)).isInstanceOf(SimulatedCrash.class);
        // Find the payment that was left behind.
        UUID id = onlyPaymentFrom(a);
        // Let the recovery run until the payment is finished.
        PaymentView done = recoverUntilFinal(id, LIMIT);
        assertThat(done.state()).isEqualTo(PaymentState.REVERSED); // Status FAILED -> reverse at once (no VOID needed).
        assertThat(balance(a)).isEqualTo(50_000L);
        // Our books and the network must tell the same story.
        assertMoneyMatchesTruth(a, 50_000, done.rrn());
    }

    @Test
    void crashInsideTx2RollsBackAndRecoveryFinishes() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        // Set the trap: the program "dies" when it reaches this point.
        crash.arm(Point.RESOLVE_IN_TX);
        // It really died there.
        assertThatThrownBy(() -> payOut(key(), a, 5_000)).isInstanceOf(SimulatedCrash.class);
        // Find the payment that was left behind.
        UUID id = onlyPaymentFrom(a);
        assertThat(payment(id).state()).isEqualTo(PaymentState.PENDING); // TX2 rolled back.
        PaymentView done = recoverUntilFinal(id, LIMIT);
        // Finished: the money has moved.
        assertThat(done.state()).isEqualTo(PaymentState.POSTED);
        // Our books and the network must tell the same story.
        assertMoneyMatchesTruth(a, 50_000, done.rrn());
    }

    @Test
    void crashInsideAReversalRollsBackBothTheMoveAndTheJournal() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        // Tell the network simulator to misbehave.
        sw.faults("DECLINE", 1, 0, false);
        // Set the trap: the program "dies" when it reaches this point.
        crash.arm(Point.RESOLVE_IN_TX);
        // It really died there.
        assertThatThrownBy(() -> payOut(key(), a, 5_000)).isInstanceOf(SimulatedCrash.class);
        // Find the payment that was left behind.
        UUID id = onlyPaymentFrom(a);
        assertThat(payment(id).journals()).extracting(JournalRef::kind).containsExactly("OUTWARD_DEBIT"); // No half reversal.
        assertThat(balance(a)).isEqualTo(45_000L);
        // Let the recovery run until the payment is finished.
        PaymentView done = recoverUntilFinal(id, LIMIT);
        // These journals were written, in this order, and no others.
        assertThat(done.journals()).extracting(JournalRef::kind).containsExactly("OUTWARD_DEBIT", "OUTWARD_REVERSAL");
        // Our books and the network must tell the same story.
        assertMoneyMatchesTruth(a, 50_000, done.rrn());
    }

    @Test
    void crashAfterTx2BeforeTheReplyIsReplayedWithoutASecondCharge() {
        // A new customer for this test only.
        UUID a = customer(50_000);
        String k = key();
        // Set the trap: the program "dies" when it reaches this point.
        crash.arm(Point.OUTWARD_AFTER_TX2);
        // It really died there.
        assertThatThrownBy(() -> payOut(k, a, 5_000)).isInstanceOf(SimulatedCrash.class);
        PaymentOutcome retry = payOut(k, a, 5_000); // The caller never got a reply, so it retries.
        assertThat(retry.replayed()).isTrue();
        // Finished: the money has moved.
        assertThat(retry.payment().state()).isEqualTo(PaymentState.POSTED);
        assertThat(balance(a)).isEqualTo(45_000L); // Charged once.
        assertMoneyMatchesTruth(a, 50_000, retry.payment().rrn());
    }

    @Test
    void crashRightAfterAVoidIsFinishedByTheNextRun() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        // Tell the network simulator to misbehave.
        sw.faults("DROP", 1, 1_500, false);
        // Send money to another bank.
        UUID id = payOut(key(), a, 5_000).payment().id();
        Thread.sleep(2_100); // Past the safe window, so the next run will VOID.
        crash.arm(Point.RECOVERY_AFTER_VOID);
        // It really died there.
        assertThatThrownBy(() -> recovery.runOnce()).isInstanceOf(SimulatedCrash.class);
        assertThat(payment(id).state()).isEqualTo(PaymentState.PENDING); // Our side did not record it...
        assertThat(sw.truthOf(payment(id).rrn()).orElseThrow().get("status")).isEqualTo("VOIDED"); // ...but the switch did.
        PaymentView done = recoverUntilFinal(id, LIMIT);
        assertThat(done.state()).isEqualTo(PaymentState.REVERSED); // Status VOIDED -> reverse.
        assertMoneyMatchesTruth(a, 50_000, done.rrn());
    }

    @Test
    void crashInsideARecoveryTransactionIsRetried() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        // Tell the network simulator to misbehave.
        sw.faults("ACCEPT_THEN_TIMEOUT", 1, 1_500, false);
        // Send money to another bank.
        UUID id = payOut(key(), a, 5_000).payment().id();
        // Set the trap: the program "dies" when it reaches this point.
        crash.arm(Point.RESOLVE_IN_TX);
        // It really died there.
        assertThatThrownBy(() -> recovery.runOnce()).isInstanceOf(SimulatedCrash.class);
        // Not finished yet, and it must say so.
        assertThat(payment(id).state()).isEqualTo(PaymentState.PENDING);
        // Let the recovery run until the payment is finished.
        PaymentView done = recoverUntilFinal(id, LIMIT);
        // Finished: the money has moved.
        assertThat(done.state()).isEqualTo(PaymentState.POSTED);
        // Our books and the network must tell the same story.
        assertMoneyMatchesTruth(a, 50_000, done.rrn());
    }

    @Test
    void crashInsideTheInwardTransactionIsRedeliveredAndCreditedOnce() throws Exception {
        // A new customer for this test only.
        UUID b = customer(0);
        crash.arm(Point.INWARD_IN_TX); // The FIRST delivery dies mid-transaction (HTTP 500).
        String rrn = sw.inward(b, 8_000);
        assertThat(sw.awaitDelivered(rrn, LIMIT)).isEqualTo("SUCCESS"); // The switch retried until we answered.
        assertThat(balance(b)).isEqualTo(8_000L);
        // Our books and the network must tell the same story.
        assertMoneyMatchesTruth(b, 0, rrn);
    }

    @Test
    void crashAfterTheInwardCommitIsAHarmlessRedelivery() throws Exception {
        // A new customer for this test only.
        UUID b = customer(0);
        crash.arm(Point.INWARD_AFTER_TX); // Saved, but the switch gets a 500 and sends it again.
        String rrn = sw.inward(b, 8_000);
        assertThat(sw.awaitDelivered(rrn, LIMIT)).isEqualTo("SUCCESS");
        long rows = owner.sql().sql("SELECT count(*) FROM payments WHERE rrn = ?").param(rrn).query(Long.class).single();
        assertThat(rows).isEqualTo(1L); // H5: one RRN, one payment.
        assertThat(balance(b)).isEqualTo(8_000L); // Credited once, not twice.
        assertMoneyMatchesTruth(b, 0, rrn);
    }
}
