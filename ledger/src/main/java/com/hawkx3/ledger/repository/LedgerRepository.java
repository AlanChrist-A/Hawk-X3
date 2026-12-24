/*
 * LedgerRepository.java - plain SQL for accounts, journals and statements.
 *
 * What this file does: every database read/write about accounts and the ledger itself.
 * Why plain SQL (JdbcClient) and not an ORM: money code should show exactly which SQL runs.
 *   Nothing is hidden, and the SQL can be read next to the migrations.
 * Who uses it: AccountService and PaymentService. Always call it inside their transactions.
 * What it relies on: the V2 triggers set account_seq, balance_after and the balance itself,
 *   and check H1 at commit. This class never touches account_balances.balance_paise directly.
 * Safe to change: queries, as long as the triggers stay the only writers of balances.
 */
package com.hawkx3.ledger.repository;

import com.hawkx3.ledger.core.JournalLine;
import com.hawkx3.ledger.core.JournalRecipe;
import com.hawkx3.ledger.service.AccountView;
import com.hawkx3.ledger.service.JournalRef;
import com.hawkx3.ledger.service.StatementLine;
import org.springframework.jdbc.core.simple.JdbcClient; // Small, readable SQL API.
import org.springframework.stereotype.Repository; // Marks a Spring-managed data-access class.

import java.time.OffsetDateTime; // Postgres TIMESTAMPTZ maps to this.
import java.util.List;
import java.util.Optional; // "Maybe a value": empty when nothing was found.
import java.util.UUID;

@Repository
public class LedgerRepository {

    private final JdbcClient sql; // Uses Spring's datasource = the limited hawk_ledger login.

    public LedgerRepository(JdbcClient sql) { // Spring passes the JdbcClient in (constructor injection).
        this.sql = sql;
    }

    /** Creates a customer or merchant account with a zero balance row. */
    public void insertAccount(UUID id, String name, String kind) {
        // normal_side 'C': customer and merchant money is a liability, so credits increase it.
        sql.sql("INSERT INTO accounts (id, name, kind, normal_side) VALUES (?, ?, ?, 'C')")
                .param(id).param(name).param(kind).update();
        sql.sql("INSERT INTO account_balances (account_id) VALUES (?)").param(id).update(); // Starts at 0 (H7 guard).
    }

    /** One account with its balance, or empty if it does not exist or is a system account. */
    public Optional<AccountView> findAccount(UUID id) {
        return sql.sql("""
                        SELECT a.id, a.name, a.kind, a.status, b.balance_paise, b.last_seq
                        FROM accounts a JOIN account_balances b ON b.account_id = a.id
                        WHERE a.id = ?""")
                .param(id)
                .query((rs, n) -> new AccountView( // Turn one result row into a record.
                        rs.getObject("id", UUID.class), rs.getString("name"), rs.getString("kind"),
                        rs.getString("status"), rs.getLong("balance_paise"), rs.getLong("last_seq")))
                .optional(); // Empty if no row.
    }

    /** Blocks or unblocks outgoing payments. False if the account is unknown, a system account or CLOSED (closed stays closed). */
    public boolean setDebitBlock(UUID id, boolean blocked) {
        return sql.sql("UPDATE accounts SET status = ? WHERE id = ? AND kind IN ('CUSTOMER', 'MERCHANT') AND status <> 'CLOSED'")
                .param(blocked ? "DEBIT_BLOCKED" : "ACTIVE").param(id).update() == 1;
    }

    /** True if the id is a customer or merchant account (the only kinds a payment may use). */
    public boolean isCustomerOrMerchant(UUID id) {
        return sql.sql("SELECT count(*) FROM accounts WHERE id = ? AND kind IN ('CUSTOMER', 'MERCHANT')")
                .param(id).query(Long.class).single() == 1;
    }

    /**
     * Writes one WHOLE journal: the header row plus every line of the recipe.
     * CAREFUL: always write a complete recipe in one transaction. The recipe is already
     * balanced in Java, and the database checks again at COMMIT (H1).
     * @param paymentId the payment it belongs to, or null (opening deposits).
     * @return the new journal's id.
     */
    public UUID postJournal(UUID paymentId, JournalRecipe recipe) {
        UUID journalId = UUID.randomUUID();
        sql.sql("INSERT INTO journals (id, payment_id, kind) VALUES (?, ?, ?)")
                .param(journalId).param(paymentId).param(recipe.kind()).update();
        for (JournalLine line : recipe.lines()) { // One ledger entry per line, in recipe order.
            // account_seq and balance_after are NOT sent: the V2 trigger fills them in.
            sql.sql("INSERT INTO ledger_entries (id, journal_id, account_id, side, amount_paise) VALUES (?, ?, ?, ?, ?)")
                    .param(UUID.randomUUID()).param(journalId).param(line.accountId())
                    .param(String.valueOf(line.side().code())).param(line.amount().paise())
                    .update();
        }
        return journalId;
    }

    /** Statement lines after a given sequence number, oldest first (simple "keyset" paging). */
    public List<StatementLine> statement(UUID accountId, long afterSeq, int limit) {
        return sql.sql("""
                        SELECT e.account_seq, e.journal_id, j.kind, j.payment_id, e.side,
                               e.amount_paise, e.balance_after, e.posted_at
                        FROM ledger_entries e JOIN journals j ON j.id = e.journal_id
                        WHERE e.account_id = ? AND e.account_seq > ?
                        ORDER BY e.account_seq
                        LIMIT ?""")
                .param(accountId).param(afterSeq).param(limit)
                .query((rs, n) -> new StatementLine(
                        rs.getLong("account_seq"), rs.getObject("journal_id", UUID.class), rs.getString("kind"),
                        rs.getObject("payment_id", UUID.class), rs.getString("side"), rs.getLong("amount_paise"),
                        rs.getLong("balance_after"), rs.getObject("posted_at", OffsetDateTime.class).toInstant()))
                .list();
    }

    /** The journals written for one payment, oldest first. */
    public List<JournalRef> journalsFor(UUID paymentId) {
        return sql.sql("SELECT id, kind FROM journals WHERE payment_id = ? ORDER BY posted_at, kind")
                .param(paymentId)
                .query((rs, n) -> new JournalRef(rs.getObject("id", UUID.class), rs.getString("kind")))
                .list();
    }
}
