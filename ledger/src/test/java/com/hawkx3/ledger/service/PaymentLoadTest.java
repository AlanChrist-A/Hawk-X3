/*
 * PaymentLoadTest.java - many concurrent payments, then a full books check.
 *
 * What it proves (Phase 2 "Done when", part 2): after N concurrent on-us payments
 *   - no deadlock or other error happened
 *   - all debits equal all credits across the whole ledger (H1)
 *   - every account's stored balance equals the sum of its own entries, with no
 *     sequence gaps (H7), and no balance is negative (H6)
 *   - the total money is unchanged, and POSTED payments = ON_US journals
 * How to run the full 100,000-payment check (takes a few minutes):
 *   .\mvnw.cmd test "-Dtest=PaymentLoadTest" "-Dhawk.load.payments=100000"
 * A normal test run uses a smaller default so everyday tests stay fast.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.core.PaymentState;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.jdbc.core.simple.JdbcClient;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.UUID;
import java.util.concurrent.Callable;

import static org.assertj.core.api.Assertions.assertThat;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class PaymentLoadTest {

    @Autowired AccountService accounts;
    @Autowired PaymentService payments;
    @Autowired JdbcClient app;

    @Test
    void booksBalanceAfterManyConcurrentPayments() throws Exception {
        int total = Integer.getInteger("hawk.load.payments", 2_000); // CHANGE ME via -Dhawk.load.payments=...
        int people = 50; // CHANGE ME: fewer accounts = more lock contention on each one.
        int threads = 8; // CHANGE ME: parallel callers. Keep at or below the connection pool size (10).
        long start = 1_000_000; // Rs 10,000 each.

        String runName = "load-" + UUID.randomUUID(); // Tags this run's accounts so the checks below find only them.
        UUID[] ids = new UUID[people];
        for (int i = 0; i < people; i++) ids[i] = accounts.open(runName, "CUSTOMER", start).id();

        Random rng = new Random(2026); // Seeded, so a failing run can be repeated exactly.
        List<Callable<PaymentOutcome>> work = new ArrayList<>(total);
        for (int i = 0; i < total; i++) {
            int from = rng.nextInt(people);
            int to = (from + 1 + rng.nextInt(people - 1)) % people; // Any other account.
            long amount = 1 + rng.nextInt(50_000); // Up to Rs 500.
            work.add(() -> payments.payOnUs("load-" + UUID.randomUUID(),
                    new PaymentRequest("ON_US", ids[from], ids[to], amount)));
        }

        long t0 = System.nanoTime(); // Start the clock.
        List<PaymentOutcome> results = PaymentServiceTest.runAll(work, threads); // Any deadlock or error throws here.
        double seconds = (System.nanoTime() - t0) / 1e9; // Elapsed time.
        long posted = results.stream().filter(r -> r.payment().state() == PaymentState.POSTED).count();
        System.out.printf("LOAD RESULT: %d payments (%d posted, %d failed) on %d threads in %.1f s = %.0f payments/s%n",
                total, posted, total - posted, threads, seconds, total / seconds); // Recorded in PHASE2_RESULTS.md.

        // H1 across the WHOLE ledger (every test's data included): debits == credits.
        Map<String, Object> sides = app.sql("""
                SELECT COALESCE(SUM(amount_paise) FILTER (WHERE side = 'D'), 0) AS d,
                       COALESCE(SUM(amount_paise) FILTER (WHERE side = 'C'), 0) AS c FROM ledger_entries""").query().singleRow();
        assertThat(((Number) sides.get("d")).longValue()).isEqualTo(((Number) sides.get("c")).longValue());

        long money = 0;
        for (UUID id : ids) {
            Map<String, Object> r = app.sql("""
                    SELECT b.balance_paise, b.last_seq,
                           COALESCE(SUM(CASE WHEN e.side = 'C' THEN e.amount_paise ELSE -e.amount_paise END), 0) AS from_entries,
                           COUNT(e.id) AS entries, COALESCE(MAX(e.account_seq), 0) AS max_seq
                    FROM account_balances b LEFT JOIN ledger_entries e ON e.account_id = b.account_id
                    WHERE b.account_id = ? GROUP BY b.balance_paise, b.last_seq""").param(id).query().singleRow();
            long stored = ((Number) r.get("balance_paise")).longValue();
            assertThat(stored).isEqualTo(((Number) r.get("from_entries")).longValue()); // H7.
            assertThat(stored).isNotNegative(); // H6.
            long n = ((Number) r.get("entries")).longValue();
            assertThat(((Number) r.get("last_seq")).longValue()).isEqualTo(n); // One sequence number per entry...
            assertThat(((Number) r.get("max_seq")).longValue()).isEqualTo(n); // ...1..n, no gaps.
            money += stored;
        }
        assertThat(money).isEqualTo(people * start); // Moved, never created or lost.

        long onUsJournals = app.sql("""
                SELECT count(*) FROM journals j
                JOIN payments p ON p.id = j.payment_id
                JOIN accounts a ON a.id = p.from_account
                WHERE j.kind = 'ON_US' AND a.name = ?""").param(runName).query(Long.class).single();
        assertThat(onUsJournals).isEqualTo(posted); // Every POSTED payment has exactly one journal, FAILED ones none.
    }
}
