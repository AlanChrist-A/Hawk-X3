/*
 * OutwardPaymentTest.java - outward payments against the REAL switch, with injected network faults.
 *
 * What it proves (Phase 3):
 *   - success posts once; a decline reverses with a NEW mirror journal; no funds never calls the switch
 *   - "money moved, reply lost" stays PENDING (never guessed), then recovery POSTS it
 *   - a lost request is VOIDED only after the safe window, then REVERSED
 *   - a late request that arrives after the VOID is refused by the switch (the VOID wins)
 *   - a late request that arrives BEFORE the window is POSTED ("not found" was not a failure)
 *   - when the switch cannot answer at all, the payment simply stays PENDING
 *   - a retry with the same key shows the payment's live state
 *   - several recovery workers at once finish each payment exactly once
 * Every test ends with the truth check: Hawk's books match the switch's truth, to the paisa.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.core.PaymentState;
import com.hawkx3.ledger.support.NetworkTestBase;
import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

import static com.hawkx3.ledger.support.TruthCheck.assertMatchesTruth;
import static com.hawkx3.ledger.support.TruthCheck.expectedBalance;
import static org.assertj.core.api.Assertions.assertThat;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class OutwardPaymentTest extends NetworkTestBase {

    private static final Duration RECOVERY_LIMIT = Duration.ofSeconds(15); // Generous; most finish in 0-3 s.

    @Test
    void successPostsOnceAndDebitsOnce() {
        // A new customer for this test only.
        UUID a = customer(50_000);
        // Send money to another bank.
        PaymentOutcome out = payOut(key(), a, 12_550);
        assertThat(out.httpStatus()).isEqualTo(201);
        // Finished: the money has moved.
        assertThat(out.payment().state()).isEqualTo(PaymentState.POSTED);
        assertThat(out.payment().journals()).extracting(JournalRef::kind).containsExactly("OUTWARD_DEBIT"); // No journal at POSTED.
        assertThat(out.payment().rrn()).startsWith("HX");
        // The balance must be exactly right.
        assertThat(balance(a)).isEqualTo(37_450L);
        assertThat(sw.truthOf(out.payment().rrn()).orElseThrow().get("status")).isEqualTo("SUCCESS");
        // Our books and the network must tell the same story.
        assertMatchesTruth(owner.sql(), sw, List.of(out.payment().rrn()));
        assertThat(balance(a)).isEqualTo(expectedBalance(sw, a, 50_000));
    }

    @Test
    void declineReversesWithANewMirrorJournal() {
        // A new customer for this test only.
        UUID a = customer(50_000);
        // Tell the network simulator to misbehave.
        sw.faults("DECLINE", 1, 0, false);
        // Send money to another bank.
        PaymentOutcome out = payOut(key(), a, 10_000);
        assertThat(out.httpStatus()).isEqualTo(200); // REVERSED.
        assertThat(out.payment().state()).isEqualTo(PaymentState.REVERSED);
        assertThat(out.payment().failureReason()).isEqualTo("BENEFICIARY_BANK_DECLINED");
        // These journals were written, in this order, and no others.
        assertThat(out.payment().journals()).extracting(JournalRef::kind).containsExactly("OUTWARD_DEBIT", "OUTWARD_REVERSAL");
        assertThat(balance(a)).isEqualTo(50_000L); // Money back.
        assertMatchesTruth(owner.sql(), sw, List.of(out.payment().rrn()));
    }

    @Test
    void insufficientFundsFailsWithoutCallingTheSwitch() {
        // A new customer for this test only.
        UUID a = customer(1_000);
        // Send money to another bank.
        PaymentOutcome out = payOut(key(), a, 1_001);
        assertThat(out.payment().state()).isEqualTo(PaymentState.FAILED);
        assertThat(out.payment().failureReason()).isEqualTo("INSUFFICIENT_FUNDS");
        assertThat(out.payment().journals()).isEmpty();
        assertThat(sw.truthOf(out.payment().rrn())).isEmpty(); // The switch never heard of it.
        assertThat(balance(a)).isEqualTo(1_000L);
    }

    @Test
    void replyLostStaysPendingThenRecoveryPosts() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        String k = key();
        sw.faults("ACCEPT_THEN_TIMEOUT", 1, 2_000, false); // Switch moves the money, reply arrives after our 1 s timeout.
        PaymentOutcome out = payOut(k, a, 5_000);
        assertThat(out.httpStatus()).isEqualTo(202); // Unknown: PENDING.
        assertThat(out.payment().state()).isEqualTo(PaymentState.PENDING);
        assertThat(balance(a)).isEqualTo(45_000L); // Debited first (rule 1).

        PaymentOutcome retry = payOut(k, a, 5_000); // The caller retries while it is still unknown.
        assertThat(retry.replayed()).isTrue();
        // Not finished yet, and it must say so.
        assertThat(retry.payment().state()).isEqualTo(PaymentState.PENDING);

        // Let the recovery run until the payment is finished.
        PaymentView done = recoverUntilFinal(out.payment().id(), RECOVERY_LIMIT);
        assertThat(done.state()).isEqualTo(PaymentState.POSTED); // Status SUCCESS -> post, never reverse.
        assertThat(payOut(k, a, 5_000).payment().state()).isEqualTo(PaymentState.POSTED); // A later retry shows the live state.
        assertThat(balance(a)).isEqualTo(45_000L);
        // Our books and the network must tell the same story.
        assertMatchesTruth(owner.sql(), sw, List.of(done.rrn()));
        // The balance must be exactly right.
        assertThat(balance(a)).isEqualTo(expectedBalance(sw, a, 50_000));
    }

    @Test
    void lostRequestIsVoidedAfterTheSafeWindowThenReversed() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        sw.faults("DROP", 1, 2_000, false); // The request never reaches the network.
        PaymentOutcome out = payOut(key(), a, 7_000);
        // Not finished yet, and it must say so.
        assertThat(out.payment().state()).isEqualTo(PaymentState.PENDING);

        recovery.runOnce(); // Inside the 2 s window: NOT_FOUND must NOT be treated as a failure.
        assertThat(payment(out.payment().id()).state()).isEqualTo(PaymentState.PENDING);

        // Let the recovery run until the payment is finished.
        PaymentView done = recoverUntilFinal(out.payment().id(), RECOVERY_LIMIT);
        // Taken back: the customer has the money again.
        assertThat(done.state()).isEqualTo(PaymentState.REVERSED);
        assertThat(done.failureReason()).isEqualTo("VOIDED");
        assertThat(sw.truthOf(done.rrn()).orElseThrow().get("status")).isEqualTo("VOIDED"); // Blocked forever.
        assertThat(balance(a)).isEqualTo(50_000L);
        // Our books and the network must tell the same story.
        assertMatchesTruth(owner.sql(), sw, List.of(done.rrn()));
    }

    @Test
    void lateRequestArrivingAfterTheVoidIsRefused() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        sw.faults("LATE", 1, 5_000, false); // Lands at the switch after 5 s, long after the 2 s window.
        PaymentOutcome out = payOut(key(), a, 3_000);
        // Let the recovery run until the payment is finished.
        PaymentView done = recoverUntilFinal(out.payment().id(), RECOVERY_LIMIT);
        assertThat(done.state()).isEqualTo(PaymentState.REVERSED); // VOIDED at about 2 s.
        Thread.sleep(4_000); // Let the late copy arrive at the switch.
        assertThat(sw.truthOf(done.rrn()).orElseThrow().get("status")).isEqualTo("VOIDED"); // The VOID won; no money moved.
        assertThat(balance(a)).isEqualTo(50_000L);
        // Our books and the network must tell the same story.
        assertMatchesTruth(owner.sql(), sw, List.of(done.rrn()));
        // The balance must be exactly right.
        assertThat(balance(a)).isEqualTo(expectedBalance(sw, a, 50_000));
    }

    @Test
    void lateRequestArrivingInsideTheWindowIsPosted() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        sw.faults("LATE", 1, 1_500, false); // Arrives at 1.5 s, before the 2 s window ends.
        PaymentOutcome out = payOut(key(), a, 3_000);
        // Not finished yet, and it must say so.
        assertThat(out.payment().state()).isEqualTo(PaymentState.PENDING);
        // Let the recovery run until the payment is finished.
        PaymentView done = recoverUntilFinal(out.payment().id(), RECOVERY_LIMIT);
        assertThat(done.state()).isEqualTo(PaymentState.POSTED); // "Not found" earlier was NOT a failure.
        assertThat(balance(a)).isEqualTo(47_000L);
        // Our books and the network must tell the same story.
        assertMatchesTruth(owner.sql(), sw, List.of(done.rrn()));
    }

    @Test
    void switchThatCannotAnswerLeavesThePaymentPending() throws Exception {
        // A new customer for this test only.
        UUID a = customer(50_000);
        sw.faults("ACCEPT_THEN_TIMEOUT", 1, 2_000, true); // Money moved, and status/VOID now answer 503.
        PaymentOutcome out = payOut(key(), a, 4_000);
        for (int i = 0; i < 10; i++) { // Well past the 2 s safe window.
            recovery.runOnce();
            Thread.sleep(300);
        }
        assertThat(payment(out.payment().id()).state()).isEqualTo(PaymentState.PENDING); // Never guessed.
        sw.clearFaults(); // The switch comes back.
        PaymentView done = recoverUntilFinal(out.payment().id(), RECOVERY_LIMIT);
        assertThat(done.state()).isEqualTo(PaymentState.POSTED); // Reversing it earlier would have created money.
        assertMatchesTruth(owner.sql(), sw, List.of(done.rrn()));
    }

    @Test
    void manyRecoveryWorkersFinishEachPaymentExactlyOnce() throws Exception {
        // A new customer for this test only.
        UUID a = customer(1_000_000);
        List<UUID> ids = new ArrayList<>();
        // Several threads, so that things really happen at the same time.
        ExecutorService pool = Executors.newFixedThreadPool(10);
        try {
            sw.faults("DROP", 10, 1_500, false); // 10 lost requests -> will be VOIDED and reversed.
            ids.addAll(sendInParallel(pool, a, 10));
            sw.faults("ACCEPT_THEN_TIMEOUT", 10, 1_500, false); // 10 lost replies -> will be posted.
            ids.addAll(sendInParallel(pool, a, 10));
            sw.clearFaults();

            // 4 workers at once, like 4 app instances, until nothing is PENDING.
            List<Future<?>> workers = new ArrayList<>();
            for (int w = 0; w < 4; w++) {
                workers.add(pool.submit(() -> {
                    long end = System.currentTimeMillis() + 20_000;
                    while (System.currentTimeMillis() < end && ids.stream().anyMatch(id -> payment(id).state() == PaymentState.PENDING)) {
                        recovery.runOnce();
                        Thread.sleep(50);
                    }
                    return null;
                }));
            }
            for (Future<?> f : workers) f.get(); // Rethrows any worker error.
        } finally {
            // Always stop the threads, also after a failure.
            pool.shutdownNow();
        }
        long posted = ids.stream().filter(id -> payment(id).state() == PaymentState.POSTED).count();
        long reversed = ids.stream().filter(id -> payment(id).state() == PaymentState.REVERSED).count();
        assertThat(posted).isEqualTo(10);
        assertThat(reversed).isEqualTo(10);
        for (UUID id : ids) { // Exactly one finishing step each, never two.
            long finishing = owner.sql().sql("SELECT count(*) FROM payment_transitions WHERE payment_id = ? AND from_state = 'PENDING'")
                    .param(id).query(Long.class).single();
            assertThat(finishing).as("finishing steps for %s", id).isEqualTo(1L);
        }
        assertThat(balance(a)).isEqualTo(1_000_000L - 10 * 1_000L); // Only the 10 posted payments left the account.
        assertMatchesTruth(owner.sql(), sw, ids.stream().map(id -> payment(id).rrn()).toList());
        // The balance must be exactly right.
        assertThat(balance(a)).isEqualTo(expectedBalance(sw, a, 1_000_000));
    }

    /** Sends n outward payments of Rs 10 at the same time; each ends PENDING because of the active fault. */
    private List<UUID> sendInParallel(ExecutorService pool, UUID from, int n) throws Exception {
        List<Future<PaymentOutcome>> futures = new ArrayList<>();
        for (int i = 0; i < n; i++) futures.add(pool.submit(() -> payOut(key(), from, 1_000)));
        List<UUID> ids = new ArrayList<>();
        for (Future<PaymentOutcome> f : futures) {
            // Wait for each one. An error inside a thread would show up here.
            PaymentOutcome out = f.get();
            // Not finished yet, and it must say so.
            assertThat(out.payment().state()).isEqualTo(PaymentState.PENDING);
            ids.add(out.payment().id());
        }
        return ids;
    }
}
