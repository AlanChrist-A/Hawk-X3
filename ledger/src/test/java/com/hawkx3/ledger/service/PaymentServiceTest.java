/*
 * PaymentServiceTest.java - checks on-us payments through the real service, as the limited app login.
 *
 * What it proves (Phase 2 "Done when", part 1):
 *   - a normal payment moves money exactly once, with one balanced journal
 *   - failures (no funds, blocked sender) save a FAILED payment and move nothing
 *   - the SAME payment fired 100 times at once posts exactly once (idempotency)
 *   - the same key with a different body is refused (a caller bug)
 *   - payments in opposite directions at the same time never deadlock
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.core.PaymentState;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.jdbc.core.simple.JdbcClient;

import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.Callable; // A task that returns a value.
import java.util.concurrent.ExecutorService; // A pool of threads that runs tasks.
import java.util.concurrent.Executors;
import java.util.concurrent.Future; // A handle to a task's result.

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class PaymentServiceTest {

    @Autowired AccountService accounts; // Opens accounts and reads balances.
    @Autowired PaymentService payments; // The code under test.
    @Autowired JdbcClient app; // Direct SQL as the app login, for checks.

    private UUID customer(long openingPaise) {
        return accounts.open("test customer", "CUSTOMER", openingPaise).id(); // Fresh account per test.
    }

    private long balance(UUID id) {
        return accounts.find(id).orElseThrow().balancePaise();
    }

    private static String key() {
        return "test-" + UUID.randomUUID(); // A unique idempotency key.
    }

    @Test
    void onUsPaymentPostsOnceWithOneBalancedJournal() {
        // A new customer for this test only.
        UUID a = customer(50_000);
        UUID b = customer(0);
        PaymentOutcome out = payments.payOnUs(key(), new PaymentRequest("ON_US", a, b, 12_550));
        assertThat(out.replayed()).isFalse(); // First time this key was seen.
        assertThat(out.payment().state()).isEqualTo(PaymentState.POSTED);
        // These journals were written, in this order, and no others.
        assertThat(out.payment().journals()).extracting(JournalRef::kind).containsExactly("ON_US");
        // The balance must be exactly right.
        assertThat(balance(a)).isEqualTo(37_450L);
        assertThat(balance(b)).isEqualTo(12_550L);
        long transitions = app.sql("SELECT count(*) FROM payment_transitions WHERE payment_id = ?")
                .param(out.payment().id()).query(Long.class).single();
        assertThat(transitions).isEqualTo(1L); // History row: (new) -> POSTED.
    }

    @Test
    void insufficientFundsSavesAFailedPaymentAndMovesNothing() {
        // A new customer for this test only.
        UUID a = customer(10_000);
        UUID b = customer(0);
        PaymentOutcome out = payments.payOnUs(key(), new PaymentRequest("ON_US", a, b, 10_001));
        assertThat(out.payment().state()).isEqualTo(PaymentState.FAILED);
        assertThat(out.payment().failureReason()).isEqualTo("INSUFFICIENT_FUNDS");
        assertThat(out.payment().journals()).isEmpty(); // No money moved, so no journal.
        assertThat(balance(a)).isEqualTo(10_000L);
        // The balance must be exactly right.
        assertThat(balance(b)).isZero();
    }

    @Test
    void blockedSenderCannotPay() {
        // A new customer for this test only.
        UUID a = customer(10_000);
        UUID b = customer(0);
        app.sql("UPDATE accounts SET status = 'DEBIT_BLOCKED' WHERE id = ?").param(a).update(); // e.g. after a risk alert.
        PaymentOutcome out = payments.payOnUs(key(), new PaymentRequest("ON_US", a, b, 100));
        assertThat(out.payment().state()).isEqualTo(PaymentState.FAILED);
        assertThat(out.payment().failureReason()).isEqualTo("SENDER_NOT_ACTIVE");
        // The balance must be exactly right.
        assertThat(balance(a)).isEqualTo(10_000L);
    }

    @Test
    void sameKeySameBodyReturnsTheSavedResult() {
        // A new customer for this test only.
        UUID a = customer(10_000);
        UUID b = customer(0);
        String k = key();
        PaymentOutcome first = payments.payOnUs(k, new PaymentRequest("ON_US", a, b, 1_000));
        PaymentOutcome again = payments.payOnUs(k, new PaymentRequest("ON_US", a, b, 1_000)); // A network retry.
        assertThat(again.replayed()).isTrue();
        assertThat(again.payment().id()).isEqualTo(first.payment().id()); // Same payment, not a new one.
        assertThat(balance(a)).isEqualTo(9_000L); // Charged once.
    }

    @Test
    void sameKeyDifferentBodyIsRefused() {
        // A new customer for this test only.
        UUID a = customer(10_000);
        UUID b = customer(0);
        String k = key();
        payments.payOnUs(k, new PaymentRequest("ON_US", a, b, 1_000));
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> payments.payOnUs(k, new PaymentRequest("ON_US", a, b, 2_000)))
                .isInstanceOf(LedgerErrors.KeyReused.class); // 422: the caller reused a key for a different payment.
        assertThat(balance(a)).isEqualTo(9_000L);
    }

    @Test
    void unknownOrSystemAccountsAreRefusedBeforeAnythingIsSaved() {
        // A new customer for this test only.
        UUID a = customer(10_000);
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> payments.payOnUs(key(), new PaymentRequest("ON_US", a, UUID.randomUUID(), 100)))
                // It must be this kind of error.
                .isInstanceOf(LedgerErrors.UnknownAccount.class);
        UUID rbi = com.hawkx3.ledger.core.SystemAccount.RBI_SETTLEMENT.id(); // Customers cannot pay the bank's own books.
        assertThatThrownBy(() -> payments.payOnUs(key(), new PaymentRequest("ON_US", a, rbi, 100)))
                .isInstanceOf(LedgerErrors.UnknownAccount.class);
    }

    @Test
    void payOnUsAcceptsOnlyOnUs() { // OUTWARD goes through OutwardPaymentService (Phase 3).
        UUID a = customer(10_000);
        // A new customer for this test only.
        UUID b = customer(0);
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> payments.payOnUs(key(), new PaymentRequest("OUTWARD", a, b, 100)))
                // It must be this kind of error.
                .isInstanceOf(LedgerErrors.UnsupportedType.class);
    }

    @Test
    void samePaymentFired100TimesAtOncePostsExactlyOnce() throws Exception {
        // A new customer for this test only.
        UUID a = customer(100_000);
        UUID b = customer(0);
        String k = key(); // ONE key shared by all 100 attempts.
        List<Callable<PaymentOutcome>> attempts = new ArrayList<>();
        for (int i = 0; i < 100; i++) attempts.add(() -> payments.payOnUs(k, new PaymentRequest("ON_US", a, b, 5_000)));
        List<PaymentOutcome> results = runAll(attempts, 20); // 20 threads racing.
        assertThat(results).extracting(r -> r.payment().id()).containsOnly(results.get(0).payment().id()); // Same payment for all.
        assertThat(results).filteredOn(r -> !r.replayed()).hasSize(1); // Exactly one real execution.
        assertThat(balance(a)).isEqualTo(95_000L); // Charged once, not 100 times.
        assertThat(balance(b)).isEqualTo(5_000L);
        long journals = app.sql("SELECT count(*) FROM journals WHERE payment_id = ?")
                .param(results.get(0).payment().id()).query(Long.class).single();
        assertThat(journals).isEqualTo(1L);
    }

    @Test
    void oppositeTransfersInParallelNeverDeadlock() throws Exception {
        // A new customer for this test only.
        UUID a = customer(1_000_000);
        UUID b = customer(1_000_000);
        List<Callable<PaymentOutcome>> work = new ArrayList<>();
        for (int i = 0; i < 200; i++) { // 200 A->B and 200 B->A, interleaved.
            work.add(() -> payments.payOnUs(key(), new PaymentRequest("ON_US", a, b, 300)));
            work.add(() -> payments.payOnUs(key(), new PaymentRequest("ON_US", b, a, 100)));
        }
        List<PaymentOutcome> results = runAll(work, 16); // Any deadlock (SQLState 40P01) would throw here.
        assertThat(results).allMatch(r -> r.payment().state() == PaymentState.POSTED);
        assertThat(balance(a)).isEqualTo(1_000_000L - 200 * 300 + 200 * 100); // Net: A sent 40,000 paise.
        assertThat(balance(b)).isEqualTo(1_000_000L + 200 * 300 - 200 * 100);
    }

    /** Runs every task on a thread pool and returns the results. Any task error fails the test. */
    static <T> List<T> runAll(List<Callable<T>> tasks, int threads) throws Exception {
        // Several threads, so that things really happen at the same time.
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        try {
            List<T> out = new ArrayList<>();
            for (Future<T> f : pool.invokeAll(tasks)) out.add(f.get()); // get() re-throws a task's exception.
            return out;
        } finally {
            pool.shutdownNow(); // Always stop the threads.
        }
    }
}
