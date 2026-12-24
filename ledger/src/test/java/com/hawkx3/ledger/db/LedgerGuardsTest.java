/*
 * LedgerGuardsTest.java - tries to break the ledger with DIRECT SQL and expects Postgres to refuse.
 *
 * What it proves (the Phase 1 "Done when"): even code that skips our Java and writes SQL
 *   straight into the database cannot break these rules:
 *     H1 every journal balances (checked at COMMIT)
 *     H2 ledger history is append-only (no UPDATE, DELETE or TRUNCATE)
 *     H3 money is whole paise above zero
 *     H6 a customer balance never goes below zero
 *     H7 every stored balance equals the sum of that account's entries
 * Who uses it: ./mvnw test (needs Docker Desktop running for Testcontainers).
 * How it works: a real Postgres 16.16 container, Flyway runs the migrations, then each test
 *   writes SQL by hand inside its own transaction.
 * CAREFUL: these attacks run as the table OWNER (the strongest login), not the limited app
 *   login. That proves the triggers hold even when table permissions would allow the change.
 *   LeastPrivilegeTest covers the app login separately.
 * Safe to change: add more attack cases. Each test makes fresh accounts, so tests do not affect each other.
 */
package com.hawkx3.ledger.db;

import com.hawkx3.ledger.LedgerSpringTest; // Shared Spring + Testcontainers setup.
import com.hawkx3.ledger.TestcontainersConfiguration.OwnerDb; // SQL access as the table owner.
import com.hawkx3.ledger.core.SystemAccount; // Fixed IDs of the bank's own accounts (1000, 2200 ...).
import org.junit.jupiter.api.BeforeEach; // Runs before every test method.
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired; // Spring fills these fields in for us.
import org.springframework.jdbc.core.simple.JdbcClient; // Small, readable API for running SQL.
import org.springframework.transaction.support.TransactionTemplate; // Runs code inside one database transaction.

import java.util.List;
import java.util.Map;
import java.util.Random; // Seeded random numbers for the many-transfers test.
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.fail;

@LedgerSpringTest // Spring + Flyway + the throwaway Postgres.
class LedgerGuardsTest {

    @Autowired OwnerDb owner; // Owner-level SQL access.
    JdbcClient sql; // Runs SQL statements as the owner.
    TransactionTemplate tx; // Wraps a block in BEGIN ... COMMIT (or ROLLBACK on error), as the owner.

    @BeforeEach
    void useOwnerLogin() {
        sql = owner.sql(); // Every attack below runs with owner rights.
        tx = owner.tx();
    }

    private static final UUID RBI = SystemAccount.RBI_SETTLEMENT.id(); // Account 1000, the bank's own cash.

    // ---------------------------------------------------------------- helpers

    /** Opens a customer account with a zero balance and returns its ID. */
    private UUID newCustomer() {
        UUID id = UUID.randomUUID(); // Fresh ID, so tests never share accounts.
        tx.executeWithoutResult(s -> { // One transaction: account and balance row appear together.
            sql.sql("INSERT INTO accounts (id, name, kind, normal_side) VALUES (?, 'test customer', 'CUSTOMER', 'C')")
                    .param(id).update(); // normal_side C: customer money is a liability, credits increase it.
            sql.sql("INSERT INTO account_balances (account_id) VALUES (?)").param(id).update(); // Starts at 0.
        });
        return id;
    }

    /** Inserts a journal header row and returns its ID (call inside a transaction). */
    private UUID journal(String kind) {
        // A new random id.
        UUID id = UUID.randomUUID();
        sql.sql("INSERT INTO journals (id, kind) VALUES (?, ?)").param(id).param(kind).update();
        return id;
    }

    /** Inserts one ledger entry by hand (call inside a transaction). side is "D" or "C". */
    private void entry(UUID journalId, UUID accountId, String side, long paise) {
        sql.sql("INSERT INTO ledger_entries (id, journal_id, account_id, side, amount_paise) VALUES (?, ?, ?, ?, ?)")
                .param(UUID.randomUUID()).param(journalId).param(accountId).param(side).param(paise).update();
    }

    /** Gives a customer money: DR 1000 RBI Settlement, CR customer. */
    private void deposit(UUID customer, long paise) {
        // Everything in here is one transaction: all of it or nothing.
        tx.executeWithoutResult(s -> {
            UUID j = journal("OPENING_DEPOSIT");
            entry(j, RBI, "D", paise);
            entry(j, customer, "C", paise);
        });
    }

    /** Moves money between two customers in one balanced journal. */
    private void transfer(UUID from, UUID to, long paise) {
        tx.executeWithoutResult(s -> {
            UUID j = journal("ON_US");
            entry(j, from, "D", paise);
            entry(j, to, "C", paise);
        });
    }

    private long balance(UUID account) {
        return sql.sql("SELECT balance_paise FROM account_balances WHERE account_id = ?").param(account).query(Long.class).single();
    }

    /**
     * Runs the attack and passes only if the database REFUSES it with the expected rule in the error.
     * We read the whole chain of causes, because Spring wraps the Postgres error in its own exception.
     */
    private void assertRefused(Runnable attack, String expectedText) {
        try {
            attack.run(); // Try to break a rule.
        } catch (RuntimeException e) {
            StringBuilder all = new StringBuilder(); // Collect every message in the cause chain.
            for (Throwable t = e; t != null; t = t.getCause()) all.append(t.getMessage()).append(" | ");
            assertThat(all.toString()).contains(expectedText); // Refused for the RIGHT reason.
            return; // Good: the database said no.
        }
        fail("CAREFUL: the database accepted an attack that should break " + expectedText); // It said yes: a real bug.
    }

    // ---------------------------------------------------------------- happy path

    @Test
    void balancedJournalCommitsAndUpdatesBalances() {
        // A new customer for this test only.
        UUID a = newCustomer();
        UUID b = newCustomer();
        deposit(a, 50_000); // Rs 500 into A.
        transfer(a, b, 12_550); // Rs 125.50 from A to B.
        assertThat(balance(a)).isEqualTo(37_450L); // 50,000 - 12,550.
        assertThat(balance(b)).isEqualTo(12_550L);
        // Each customer entry got the next sequence number and the balance right after it.
        List<Map<String, Object>> rows = sql.sql(
                "SELECT account_seq, balance_after FROM ledger_entries WHERE account_id = ? ORDER BY account_seq")
                .param(a).query().listOfRows();
        assertThat(rows).extracting(r -> ((Number) r.get("account_seq")).longValue()).containsExactly(1L, 2L);
        assertThat(rows).extracting(r -> ((Number) r.get("balance_after")).longValue()).containsExactly(50_000L, 37_450L);
    }

    // ---------------------------------------------------------------- H1 balanced journals

    @Test
    void h1_unbalancedJournalCannotCommit() {
        // A new customer for this test only.
        UUID a = newCustomer();
        // The database must refuse this and name the broken rule.
        assertRefused(() -> tx.executeWithoutResult(s -> {
            UUID j = journal("OPENING_DEPOSIT");
            entry(j, RBI, "D", 10_000); // Debit Rs 100...
            entry(j, a, "C", 9_999); // ...but credit only Rs 99.99. The check runs at COMMIT.
        }), "H1");
        assertThat(balance(a)).isZero(); // The whole transaction rolled back, so nothing changed.
    }

    @Test
    void h1_oneSidedJournalCannotCommit() {
        // A new customer for this test only.
        UUID a = newCustomer();
        // The database must refuse this and name the broken rule.
        assertRefused(() -> tx.executeWithoutResult(s -> {
            UUID j = journal("OPENING_DEPOSIT");
            entry(j, a, "C", 10_000); // Money from nowhere: a credit with no matching debit.
        }), "H1");
    }

    @Test
    void h1_emptyJournalCannotCommit() {
        assertRefused(() -> tx.executeWithoutResult(s -> journal("ON_US")), "H1"); // A header with no entries.
    }

    // ---------------------------------------------------------------- H2 append-only

    @Test
    void h2_entriesCannotBeEditedDeletedOrTruncated() {
        // A new customer for this test only.
        UUID a = newCustomer();
        // Give them money to start with.
        deposit(a, 10_000);
        // The database must refuse this and name the broken rule.
        assertRefused(() -> sql.sql("UPDATE ledger_entries SET amount_paise = 1 WHERE account_id = ?").param(a).update(), "H2");
        assertRefused(() -> sql.sql("DELETE FROM ledger_entries WHERE account_id = ?").param(a).update(), "H2");
        assertRefused(() -> sql.sql("TRUNCATE ledger_entries CASCADE").update(), "H2");
        assertThat(balance(a)).isEqualTo(10_000L); // Untouched.
    }

    @Test
    void h2_journalsCannotBeEditedOrDeleted() {
        // A new customer for this test only.
        UUID a = newCustomer();
        // Give them money to start with.
        deposit(a, 10_000);
        // The database must refuse this and name the broken rule.
        assertRefused(() -> sql.sql("UPDATE journals SET kind = 'FAKE'").update(), "H2");
        assertRefused(() -> sql.sql("DELETE FROM journals").update(), "H2");
        assertRefused(() -> sql.sql("TRUNCATE journals CASCADE").update(), "H2");
    }

    // ---------------------------------------------------------------- H3 positive whole paise

    @Test
    void h3_zeroOrNegativeAmountsAreRefused() {
        // A new customer for this test only.
        UUID a = newCustomer();
        // Give them money to start with.
        deposit(a, 10_000);
        assertRefused(() -> transfer(a, newCustomer(), 0), "H3"); // Zero.
        assertRefused(() -> transfer(a, newCustomer(), -500), "H3"); // Negative.
        assertThat(balance(a)).isEqualTo(10_000L); // Nothing moved.
    }

    // ---------------------------------------------------------------- H6 no overdraft

    @Test
    void h6_customerBalanceCannotGoNegative() {
        // A new customer for this test only.
        UUID a = newCustomer();
        UUID b = newCustomer();
        deposit(a, 10_000); // A has Rs 100.
        assertRefused(() -> transfer(a, b, 10_001), "balance_never_negative"); // Tries to send Rs 100.01.
        assertThat(balance(a)).isEqualTo(10_000L);
        // The balance must be exactly right.
        assertThat(balance(b)).isZero();
        transfer(a, b, 10_000); // Sending exactly everything is fine.
        assertThat(balance(a)).isZero();
    }

    // ---------------------------------------------------------------- H7 balance = sum of entries

    @Test
    void h7_balanceCannotBeChangedDirectly() {
        // A new customer for this test only.
        UUID a = newCustomer();
        // The database must refuse this and name the broken rule.
        assertRefused(() -> sql.sql("UPDATE account_balances SET balance_paise = 1000000 WHERE account_id = ?").param(a).update(), "H7");
        assertRefused(() -> sql.sql("DELETE FROM account_balances WHERE account_id = ?").param(a).update(), "H7");
        assertRefused(() -> sql.sql("TRUNCATE account_balances").update(), "H2");
        // The balance must be exactly right.
        assertThat(balance(a)).isZero();
    }

    @Test
    void h7_newBalanceRowsMustStartAtZero() {
        // A new random id.
        UUID id = UUID.randomUUID();
        // The database must refuse this and name the broken rule.
        assertRefused(() -> tx.executeWithoutResult(s -> {
            sql.sql("INSERT INTO accounts (id, name, kind, normal_side) VALUES (?, 'rich', 'CUSTOMER', 'C')").param(id).update();
            sql.sql("INSERT INTO account_balances (account_id, balance_paise) VALUES (?, 1000000)").param(id).update(); // Money from nowhere.
        }), "H7");
    }

    @Test
    void h7_customerWithoutBalanceRowCannotReceiveEntries() {
        // A new random id.
        UUID id = UUID.randomUUID();
        sql.sql("INSERT INTO accounts (id, name, kind, normal_side) VALUES (?, 'no balance row', 'CUSTOMER', 'C')").param(id).update();
        // Without this guard, the account would be treated like a system account and skip the overdraft check.
        assertRefused(() -> deposit(id, 10_000), "H7");
    }

    @Test
    void h7_systemAccountsCannotGetABalanceRow() {
        // System accounts (like 2200) are "hot": every payment touches them, so they keep no locked balance row.
        assertRefused(() -> sql.sql("INSERT INTO account_balances (account_id) VALUES (?)").param(RBI).update(), "H7");
    }

    @Test
    void h7_forgedSequenceAndBalanceAreOverwritten() {
        // A new customer for this test only.
        UUID a = newCustomer();
        // Everything in here is one transaction: all of it or nothing.
        tx.executeWithoutResult(s -> {
            UUID j = journal("OPENING_DEPOSIT");
            entry(j, RBI, "D", 5_000);
            // The caller tries to choose its own sequence number and "balance after". The trigger must ignore both.
            sql.sql("INSERT INTO ledger_entries (id, journal_id, account_id, side, amount_paise, account_seq, balance_after) "
                            + "VALUES (?, ?, ?, 'C', 5000, 999, 99999999)")
                    .param(UUID.randomUUID()).param(j).param(a).update();
        });
        Map<String, Object> row = sql.sql("SELECT account_seq, balance_after FROM ledger_entries WHERE account_id = ?")
                .param(a).query().singleRow();
        assertThat(((Number) row.get("account_seq")).longValue()).isEqualTo(1L); // Real next number.
        assertThat(((Number) row.get("balance_after")).longValue()).isEqualTo(5_000L); // Real balance.
    }

    @Test
    void h1_h6_h7_holdAfterManyRandomTransfers() {
        Random rng = new Random(7); // Seeded: the same "random" run every time, so failures can be repeated.
        UUID[] people = {newCustomer(), newCustomer(), newCustomer(), newCustomer(), newCustomer()};
        for (UUID p : people) deposit(p, 100_000); // Everyone starts with Rs 1,000.
        int refused = 0; // Overdrafts the database blocked.
        for (int i = 0; i < 300; i++) { // CHANGE ME: more transfers = stronger test, slower run.
            UUID from = people[rng.nextInt(people.length)];
            UUID to = people[rng.nextInt(people.length)];
            if (from.equals(to)) continue; // Skip paying yourself.
            try {
                transfer(from, to, 1 + rng.nextInt(60_000)); // Up to Rs 600, so some must overdraw.
            } catch (RuntimeException overdraft) {
                refused++; // H6 said no. That is expected sometimes.
            }
        }
        assertThat(refused).as("some transfers should overdraw").isPositive(); // Proves the test really hit the H6 path.
        for (UUID p : people) {
            // H7: stored balance == credits - debits for that account, and sequence numbers have no gaps.
            Map<String, Object> r = sql.sql("""
                    SELECT b.balance_paise,
                           b.last_seq,
                           COALESCE(SUM(CASE WHEN e.side = 'C' THEN e.amount_paise ELSE -e.amount_paise END), 0) AS from_entries,
                           COUNT(e.id) AS entries,
                           COALESCE(MAX(e.account_seq), 0) AS max_seq
                    FROM account_balances b LEFT JOIN ledger_entries e ON e.account_id = b.account_id
                    WHERE b.account_id = ? GROUP BY b.balance_paise, b.last_seq""").param(p).query().singleRow();
            long stored = ((Number) r.get("balance_paise")).longValue();
            assertThat(stored).isEqualTo(((Number) r.get("from_entries")).longValue()); // H7.
            assertThat(stored).isNotNegative(); // H6.
            long entries = ((Number) r.get("entries")).longValue();
            assertThat(((Number) r.get("last_seq")).longValue()).isEqualTo(entries); // One sequence number per entry...
            assertThat(((Number) r.get("max_seq")).longValue()).isEqualTo(entries); // ...numbered 1..n with no gaps.
        }
        long total = 0; // Money is only moved between customers, never created, after the deposits.
        for (UUID p : people) total += balance(p);
        assertThat(total).isEqualTo(500_000L); // 5 people x Rs 1,000.
        // H1 across the whole ledger: all debits equal all credits.
        Map<String, Object> sides = sql.sql("""
                SELECT COALESCE(SUM(amount_paise) FILTER (WHERE side = 'D'), 0) AS d,
                       COALESCE(SUM(amount_paise) FILTER (WHERE side = 'C'), 0) AS c FROM ledger_entries""").query().singleRow();
        assertThat(((Number) sides.get("d")).longValue()).isEqualTo(((Number) sides.get("c")).longValue());
    }
}
