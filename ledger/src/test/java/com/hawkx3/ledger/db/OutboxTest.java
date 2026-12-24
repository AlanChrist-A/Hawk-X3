/*
 * OutboxTest.java - proves the transactional outbox (Phase 4, guarantee H9) inside Postgres.
 *
 * What it proves:
 *   - every ledger entry gets exactly one 'ledger.entry.posted' event, and every such event
 *     points at a real entry (no change without its event, no event without its change)
 *   - every payment's latest event shows its current state and version
 *   - a transaction that rolls back leaves NO event behind
 *   - one account's events carry account_seq 1, 2, 3 ... with no gaps, and their IDs sort in time order
 *   - the app login cannot write, edit or delete events; even the owner cannot edit or delete them
 *   - the CDC login (hawk_cdc) can stream the WAL and read the outbox, and nothing else
 * What it does NOT cover: Kafka and Debezium. Those are proven by the Python kill test
 *   (src/hawk/phase4/kill_test.py), as chosen on the Phase 4 question card.
 */
package com.hawkx3.ledger.db;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.TestcontainersConfiguration.OwnerDb;
import com.hawkx3.ledger.service.AccountService;
import com.hawkx3.ledger.service.PaymentOutcome;
import com.hawkx3.ledger.service.PaymentRequest;
import com.hawkx3.ledger.service.PaymentService;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.jdbc.core.simple.JdbcClient;

import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class OutboxTest {

    @Autowired AccountService accounts; // Opens accounts (each opening deposit is a journal too).
    @Autowired PaymentService payments; // Real on-us payments.
    @Autowired JdbcClient app; // SQL as the limited app login.
    @Autowired OwnerDb owner; // SQL as the table owner, for checks and attacks.

    private UUID customer(long openingPaise) {
        return accounts.open("outbox test", "CUSTOMER", openingPaise).id();
    }

    private PaymentOutcome pay(UUID from, UUID to, long paise) {
        return payments.payOnUs("outbox-" + UUID.randomUUID(), new PaymentRequest("ON_US", from, to, paise));
    }

    @Test
    void everyEntryHasExactlyOneEventAndEveryEventHasItsEntry() {
        // A new customer for this test only.
        UUID a = customer(50_000);
        UUID b = customer(0);
        pay(a, b, 1_000);
        pay(b, a, 400);
        JdbcClient sql = owner.sql();
        // Entries with no event, or with more than one (whole database, not only this test).
        long badEntries = sql.sql("""
                SELECT count(*) FROM ledger_entries e
                WHERE (SELECT count(*) FROM outbox o
                       WHERE o.aggregatetype = 'entries' AND (o.payload->>'entry_id')::uuid = e.id) <> 1
                """).query(Long.class).single();
        // Events that point at no entry.
        long orphanEvents = sql.sql("""
                SELECT count(*) FROM outbox o WHERE o.aggregatetype = 'entries'
                AND NOT EXISTS (SELECT 1 FROM ledger_entries e WHERE e.id = (o.payload->>'entry_id')::uuid)
                """).query(Long.class).single();
        assertThat(badEntries).isZero();
        assertThat(orphanEvents).isZero();
    }

    @Test
    void latestPaymentEventShowsCurrentStateAndVersion() {
        // A new customer for this test only.
        UUID a = customer(50_000);
        UUID b = customer(0);
        UUID paymentId = pay(a, b, 2_500).payment().id();
        payments.refund(paymentId); // POSTED -> REFUNDED: a second payment event.
        List<String> states = owner.sql().sql("""
                SELECT payload->>'to_state' FROM outbox
                WHERE aggregatetype = 'payments' AND aggregateid = ? ORDER BY (payload->>'version')::int
                """).param(paymentId.toString()).query(String.class).list();
        assertThat(states).containsExactly("POSTED", "REFUNDED"); // One event per state, in order.
        long mismatched = owner.sql().sql("""
                SELECT count(*) FROM payments p WHERE NOT EXISTS (
                  SELECT 1 FROM outbox o WHERE o.aggregatetype = 'payments' AND o.aggregateid = p.id::text
                  AND o.payload->>'to_state' = p.state AND (o.payload->>'version')::int = p.version)
                """).query(Long.class).single();
        assertThat(mismatched).isZero(); // Every payment's current state has its event.
    }

    @Test
    void eventsCarryCurrencySinceV8() {
        // Phase 8: V8 added ONE optional field to both events. Tests run every migration, so new events have it.
        UUID a = customer(50_000);
        // A new customer for this test only.
        UUID b = customer(0);
        UUID paymentId = pay(a, b, 700).payment().id();
        List<String> currencies = owner.sql().sql("""
                SELECT DISTINCT payload->>'currency' FROM outbox
                WHERE (aggregatetype = 'payments' AND aggregateid = ?)
                   OR (aggregatetype = 'entries' AND payload->>'payment_id' = ?)
                """).param(paymentId.toString()).param(paymentId.toString()).query(String.class).list();
        assertThat(currencies).containsExactly("INR"); // Every event of this payment: entries and state change.
        long schemaVersions = owner.sql().sql("""
                SELECT count(DISTINCT payload->>'schema_version') FROM outbox
                WHERE aggregateid = ? OR payload->>'payment_id' = ?
                """).param(paymentId.toString()).param(paymentId.toString()).query(Long.class).single();
        assertThat(schemaVersions).isEqualTo(1L); // Still schema_version 1: an optional field is not a new version.
    }

    @Test
    void rolledBackMoneyLeavesNoEvent() {
        UUID journal = UUID.randomUUID();
        // An unbalanced journal (one debit, no credit): H1 refuses it at COMMIT, so everything rolls back.
        assertThatThrownBy(() -> owner.tx().executeWithoutResult(s -> {
            owner.sql().sql("INSERT INTO journals (id, kind) VALUES (?, 'TEST')").param(journal).update();
            owner.sql().sql("INSERT INTO ledger_entries (id, journal_id, account_id, side, amount_paise) "
                            + "VALUES (?, ?, '00000000-0000-0000-0000-000000001000', 'D', 100)")
                    .param(UUID.randomUUID()).param(journal).update();
        })).hasStackTraceContaining("H1");
        long events = owner.sql().sql("SELECT count(*) FROM outbox WHERE payload->>'journal_id' = ?")
                .param(journal.toString()).query(Long.class).single();
        assertThat(events).isZero(); // The event rolled back together with the money.
    }

    @Test
    void oneAccountsEventsHaveNoGapsAndSortInTimeOrder() {
        UUID a = customer(50_000); // Entry 1: opening deposit.
        UUID b = customer(50_000);
        for (int i = 0; i < 5; i++) {
            pay(a, b, 100); // Entries 2..6 for a.
        }
        String key = a.toString();
        List<Long> seqById = owner.sql().sql("""
                SELECT (payload->>'account_seq')::bigint FROM outbox
                WHERE aggregatetype = 'entries' AND aggregateid = ? ORDER BY id
                """).param(key).query(Long.class).list();
        assertThat(seqById).containsExactly(1L, 2L, 3L, 4L, 5L, 6L); // No gaps, and ID order = time order (UUIDv7).
    }

    @Test
    void appCannotForgeEditOrDeleteEvents() {
        // This login must not be allowed to do this.
        refused("INSERT INTO outbox (aggregatetype, aggregateid, type, payload) VALUES ('entries', 'x', 'fake', '{}')");
        refused("UPDATE outbox SET payload = '{}'");
        refused("DELETE FROM outbox");
        refused("SELECT * FROM outbox"); // The app does not even read events.
    }

    @Test
    void evenTheOwnerCannotEditOrDeleteEvents() {
        customer(1_000); // Makes sure at least one event exists.
        assertThatThrownBy(() -> owner.sql().sql("UPDATE outbox SET type = 'x'").update()).hasStackTraceContaining("H2");
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> owner.sql().sql("DELETE FROM outbox").update()).hasStackTraceContaining("H2");
        assertThatThrownBy(() -> owner.sql().sql("TRUNCATE outbox").update()).hasStackTraceContaining("H2");
    }

    @Test
    void cdcLoginCanStreamAndReadOnlyTheOutbox() {
        JdbcClient sql = owner.sql();
        assertThat(sql.sql("SELECT rolreplication FROM pg_roles WHERE rolname = 'hawk_cdc'").query(Boolean.class).single()).isTrue();
        // Ask Postgres itself if this login has this right.
        assertThat(sql.sql("SELECT has_table_privilege('hawk_cdc', 'outbox', 'SELECT')").query(Boolean.class).single()).isTrue();
        assertThat(sql.sql("SELECT has_table_privilege('hawk_cdc', 'outbox', 'INSERT')").query(Boolean.class).single()).isFalse();
        assertThat(sql.sql("SELECT has_table_privilege('hawk_cdc', 'ledger_entries', 'SELECT')").query(Boolean.class).single()).isFalse();
        assertThat(sql.sql("SELECT has_table_privilege('hawk_cdc', 'payments', 'SELECT')").query(Boolean.class).single()).isFalse();
        List<String> published = sql.sql("SELECT tablename FROM pg_publication_tables WHERE pubname = 'hawk_outbox_pub'")
                .query(String.class).list();
        assertThat(published).containsExactly("outbox"); // Debezium sees the outbox and nothing else.
    }

    /** Expects a permission error from the app login (not just any error). */
    private void refused(String statement) {
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> app.sql(statement).query().listOfRows())
                // And it must fail for the right reason.
                .hasStackTraceContaining("permission denied");
    }
}
