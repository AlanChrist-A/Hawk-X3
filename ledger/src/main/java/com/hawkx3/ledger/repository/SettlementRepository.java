/*
 * SettlementRepository.java - plain SQL for the Phase 5 tables settlement_postings and adjustments.
 *
 * What this file does: reads and writes the two "this already happened" tables that make
 *   settlement and adjustments safe to repeat (the primary keys are the idempotency guards).
 * Who uses it: SettlementService and AdjustmentService, always inside their transactions.
 * Safe to change: queries. Both tables are append-only (V6 triggers), so there is no UPDATE here.
 */
package com.hawkx3.ledger.repository;

import org.springframework.jdbc.core.simple.JdbcClient; // Small, readable SQL API.
import org.springframework.stereotype.Repository; // Marks a Spring-managed data-access class.

import java.util.Optional; // Empty when nothing was found.
import java.util.UUID;

// @Repository = this class talks to the database. Spring makes one object and shares it.
@Repository
public class SettlementRepository {

    /** One row of settlement_postings. */
    public record Posting(int cycle, String fileSha256, UUID journalId, long matchedOutward, long matchedInward,
                          long fileOutward, long fileInward) {}

    /** One row of adjustments. */
    public record Adjustment(String reference, String rrn, String breakType, UUID journalId, String debitCode,
                             String creditCode, long amountPaise, String reason) {}

    private final JdbcClient sql; // The limited hawk_ledger login.

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public SettlementRepository(JdbcClient sql) {
        // Keep it in a field, so the methods below can use it.
        this.sql = sql;
    }

    /**
     * Takes a transaction-long lock named after the cycle. Two "post cycle 7" calls arriving
     * together now run one after the other, so the second one sees the first one's row.
     * pg_advisory_xact_lock = a lock on a NUMBER (not a row); it is released at COMMIT/ROLLBACK.
     * CHANGE ME: 5_000_000 is just an offset so these numbers never clash with other advisory locks.
     */
    public void lockCycle(int cycle) {
        // An advisory lock = a lock on a number we choose. Two settlements of the same cycle now run one after the other.
        sql.sql("SELECT pg_advisory_xact_lock(?)").param(5_000_000L + cycle).query((rs, n) -> 1).single();
    }

    /** Same idea for an adjustment reference: hashtext() turns the text into a lock number. */
    public void lockReference(String reference) {
        // The same trick for corrections: hashtext turns the reference into a number.
        sql.sql("SELECT pg_advisory_xact_lock(hashtext(?))").param("adj:" + reference).query((rs, n) -> 1).single();
    }

    /** The posting for a cycle, if that cycle is already settled. */
    public Optional<Posting> findPosting(int cycle) {
        // Was this cycle settled before? If so, with which values?
        return sql.sql("""
                        SELECT cycle, file_sha256, journal_id, matched_outward, matched_inward, file_outward, file_inward
                        FROM settlement_postings WHERE cycle = ?""")
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(cycle)
                // Turn each database row (rs) into a Java object.
                .query((rs, n) -> new Posting(rs.getInt("cycle"), rs.getString("file_sha256"),
                        rs.getObject("journal_id", UUID.class), rs.getLong("matched_outward"),
                        rs.getLong("matched_inward"), rs.getLong("file_outward"), rs.getLong("file_inward")))
                // Zero or one row. Optional forces the caller to think about "not found".
                .optional();
    }

    /** True if this file already settled SOME cycle (one file may settle only one cycle). */
    public boolean fileAlreadyUsed(String sha256) {
        // A file's SHA-256 is its fingerprint: the same content always gives the same value.
        return sql.sql("SELECT count(*) FROM settlement_postings WHERE file_sha256 = ?")
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(sha256).query(Long.class).single() > 0;
    }

    /** Saves a new posting row (the journal must already exist in this transaction). */
    public void insertPosting(Posting p) {
        // Remember what was settled, so a second try can be compared with it.
        sql.sql("""
                        INSERT INTO settlement_postings
                          (cycle, file_sha256, journal_id, matched_outward, matched_inward, file_outward, file_inward)
                        VALUES (?, ?, ?, ?, ?, ?, ?)""")
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(p.cycle()).param(p.fileSha256()).param(p.journalId()).param(p.matchedOutward())
                .param(p.matchedInward()).param(p.fileOutward()).param(p.fileInward())
                // Run it. The result is how many rows changed.
                .update();
    }

    /** The adjustment saved under this reference, if any. */
    public Optional<Adjustment> findAdjustment(String reference) {
        // Find a correction by the reference the caller chose.
        return sql.sql("""
                        SELECT reference, rrn, break_type, journal_id, debit_code, credit_code, amount_paise, reason
                        FROM adjustments WHERE reference = ?""")
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(reference)
                // Turn each database row (rs) into a Java object.
                .query((rs, n) -> new Adjustment(rs.getString("reference"), rs.getString("rrn"),
                        rs.getString("break_type"), rs.getObject("journal_id", UUID.class),
                        rs.getString("debit_code"), rs.getString("credit_code"), rs.getLong("amount_paise"),
                        rs.getString("reason")))
                // Zero or one row. Optional forces the caller to think about "not found".
                .optional();
    }

    /** Saves a new adjustment row (its journal must already exist in this transaction). */
    public void insertAdjustment(Adjustment a) {
        // Save the correction together with its reason, so a reader later knows why it was made.
        sql.sql("""
                        INSERT INTO adjustments
                          (reference, rrn, break_type, journal_id, debit_code, credit_code, amount_paise, reason)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""")
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(a.reference()).param(a.rrn()).param(a.breakType()).param(a.journalId())
                .param(a.debitCode()).param(a.creditCode()).param(a.amountPaise()).param(a.reason())
                // Run it. The result is how many rows changed.
                .update();
    }
}
