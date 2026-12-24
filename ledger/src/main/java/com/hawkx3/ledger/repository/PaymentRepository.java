/*
 * PaymentRepository.java - plain SQL for payments, idempotency keys and account locks.
 *
 * What this file does: claims idempotency keys, locks accounts in a fixed order, saves
 *   payments and their state history, moves payments between states, and hands PENDING
 *   outward payments to recovery.
 * Who uses it: the payment services and RecoveryWorker, always inside their transactions.
 * Safe to change: queries. Keep the ORDER BY in lockInIdOrder (it prevents deadlocks), the
 *   "AND state = ?" in moveState (it stops two workers making the same move), and the
 *   SKIP LOCKED in claimDuePending (it stops two workers taking the same payment).
 */
package com.hawkx3.ledger.repository;

import com.hawkx3.ledger.core.Money;
import com.hawkx3.ledger.core.PaymentState;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.LinkedHashMap; // A map that remembers insertion order (= lock order).
import java.util.Map;
import java.util.Optional;
import java.util.UUID;

// @Repository = this class talks to the database. Spring makes one object and shares it.
@Repository
public class PaymentRepository {

    /** A saved idempotency key. paymentId == null means the first request has not finished. */
    public record KeyRecord(String requestHash, UUID paymentId, String responseBody) {}

    /** An account row we hold a lock on, with what the payment checks need. */
    public record LockedAccount(UUID id, String status, long balancePaise) {}

    /** A payment row (without its journals). rrn/counterparty are null for on-us payments. */
    public record PaymentRow(UUID id, String type, UUID fromAccount, UUID toAccount, long amountPaise,
                             PaymentState state, String failureReason, String rrn, String counterparty,
                             UUID originalPaymentId, OffsetDateTime createdAt) {}

    /** A PENDING outward payment that recovery has just claimed. ageSeconds uses the database clock. */
    public record DuePayment(UUID id, String rrn, double ageSeconds, int attempts) {}

    // Spring's small helper for running SQL.
    private final JdbcClient sql;

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public PaymentRepository(JdbcClient sql) {
        // Keep it in a field, so the methods below can use it.
        this.sql = sql;
    }

    /**
     * Tries to claim an idempotency key. Returns true if THIS request is the first with the key.
     * CAREFUL: ON CONFLICT DO NOTHING lets Postgres pick exactly one winner (H4). If another
     * transaction holds the same key but has not committed, this statement WAITS for it, then
     * returns "not claimed" if it committed, or claims the key if it rolled back.
     */
    public boolean claimKey(String key, String requestHash) {
        // CAREFUL: the heart of "pay only once". If the key exists already, ON CONFLICT DO NOTHING inserts 0 rows.
        int inserted = sql.sql("INSERT INTO idempotency_keys (key, request_hash) VALUES (?, ?) ON CONFLICT (key) DO NOTHING")
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(key).param(requestHash).update();
        return inserted == 1; // 1 row = we won; 0 rows = someone already has it.
    }

    /** Reads a key someone else already claimed. */
    public Optional<KeyRecord> findKey(String key) {
        // Read what we saved for this key: the request's fingerprint, the payment and the first answer.
        return sql.sql("SELECT request_hash, payment_id, response_body::text AS body FROM idempotency_keys WHERE key = ?")
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(key)
                // Turn each database row (rs) into a Java object.
                .query((rs, n) -> new KeyRecord(rs.getString("request_hash"), rs.getObject("payment_id", UUID.class),
                        rs.getString("body")))
                // Zero or one row. Optional forces the caller to think about "not found".
                .optional();
    }

    /** Saves the final response for a key, so retries get exactly the same answer. */
    public void completeKey(String key, UUID paymentId, int httpStatus, String responseJson) {
        // Fill in the result, so every later retry gets this same payment.
        sql.sql("""
                        UPDATE idempotency_keys
                        SET payment_id = ?, response_status = ?, response_body = ?::jsonb, completed_at = now()
                        WHERE key = ?""")
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(paymentId).param(httpStatus).param(responseJson).param(key).update();
    }

    /**
     * Locks two accounts' balance rows, ALWAYS in ascending id order, until COMMIT.
     * CAREFUL: this order is what prevents deadlocks. If A pays B while B pays A, both
     * transactions lock the smaller id first, so one simply waits for the other.
     * The locking happens inside the database function hawk_lock_accounts (V3), because the
     * app login is not allowed to run SELECT ... FOR UPDATE on balances itself.
     */
    public Map<UUID, LockedAccount> lockInIdOrder(UUID first, UUID second) {
        // LinkedHashMap keeps the order, which is the locking order.
        Map<UUID, LockedAccount> locked = new LinkedHashMap<>();
        // This database function locks the balance rows with the smaller id first. Everybody uses the same order, so no deadlock.
        sql.sql("SELECT id, status, balance_paise FROM hawk_lock_accounts(?, ?)")
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(first).param(second)
                // Turn each database row (rs) into a Java object.
                .query((rs, n) -> new LockedAccount(rs.getObject("id", UUID.class), rs.getString("status"), rs.getLong("balance_paise")))
                // Collect all the rows into a list.
                .list()
                .forEach(acc -> locked.put(acc.id(), acc)); // Keep them by id for easy lookup.
        // The caller looks up sender and receiver by id.
        return locked;
    }

    /** Saves a new on-us payment. The V3 trigger refuses any start state other than PENDING, POSTED or FAILED (H8). */
    public void insertPayment(UUID id, String type, UUID from, UUID to, Money amount, PaymentState state, String failureReason) {
        // The short form for on-us payments: no network number, no outside person, no recheck time.
        insertPayment(id, type, from, to, amount, state, failureReason, null, null, null, null);
    }

    /**
     * Saves a new payment of any type (Phase 3).
     * @param rrn           network reference (OUTWARD/INWARD), null for on-us. UNIQUE (H5).
     * @param counterparty  the outside VPA, null for on-us.
     * @param originalId    for a refund arriving as an inward payment: the payment it refunds.
     * @param checkAfter    for PENDING: when recovery should first look at it; null = never.
     */
    public void insertPayment(UUID id, String type, UUID from, UUID to, Money amount, PaymentState state,
                              // The long form, used by outward and inward payments.
                              String failureReason, String rrn, String counterparty, UUID originalId,
                              Duration checkAfter) {
        // next_check_at = when the recovery worker should look at it. It is empty for finished payments.
        sql.sql("""
                        INSERT INTO payments (id, type, from_account, to_account, amount_paise, state, failure_reason,
                                              rrn, counterparty, original_payment_id, next_check_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                                CASE WHEN ?::float8 IS NULL THEN NULL ELSE now() + make_interval(secs => ?::float8) END)""")
                // One value for each ? above, in the same order.
                .param(id).param(type).param(from).param(to).param(amount.paise()).param(state.name()).param(failureReason)
                // The network reference, the person at the other bank, and the original payment of a refund.
                .param(rrn).param(counterparty).param(originalId)
                .param(seconds(checkAfter)).param(seconds(checkAfter)) // Same value twice: once for the NULL test, once for the time.
                // Run it. The result is how many rows changed.
                .update();
    }

    /** A Duration as decimal seconds for SQL, or null. */
    private static Double seconds(Duration d) {
        // Postgres wants seconds as a number; a Duration holds nanoseconds.
        return d == null ? null : d.toNanos() / 1_000_000_000.0;
    }

    /**
     * Moves a payment from one state to another, ONLY if it is still in the expected state.
     * CAREFUL: this "compare and set" is what stops the live request and recovery (or two
     * recovery workers) from both finishing the same payment. The loser gets false and must
     * write nothing. The V3 trigger checks the move itself is allowed (H8).
     * @param reason saved in failure_reason when not null (e.g. why a payment was reversed).
     * @return true if this call made the move.
     */
    public boolean moveState(UUID id, PaymentState from, PaymentState to, String reason) {
        // CAREFUL: "AND state = ?" makes this safe. If somebody else moved the payment first, 0 rows change.
        int changed = sql.sql("""
                        UPDATE payments
                        SET state = ?, failure_reason = COALESCE(?, failure_reason), next_check_at = NULL
                        WHERE id = ? AND state = ?""")
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(to.name()).param(reason).param(id).param(from.name())
                // Run it. The result is how many rows changed.
                .update();
        // true = we made the move. false = somebody else was faster, so do nothing more.
        return changed == 1;
    }

    /** The payment with this network reference, or empty. */
    public Optional<PaymentRow> findByRrn(String rrn) {
        // Find a payment by its network reference.
        return findWhere("rrn = ?", rrn);
    }

    /**
     * Recovery's "take a batch of work" step, in ONE statement:
     *   1. find PENDING outward payments whose check time has come, oldest first;
     *   2. lock them with FOR UPDATE SKIP LOCKED (rows another worker is claiming are skipped,
     *      not waited for, so two workers never take the same payment);
     *   3. push their next check into the future (exponential backoff: base, 2x, 4x ... up to max)
     *      and count the attempt. This "lease" keeps them away from other workers after COMMIT.
     */
    public List<DuePayment> claimDuePending(int limit, Duration backoffBase, Duration backoffMax) {
        // Claim a batch: choose due payments, push their next check into the future, and return them.
        return sql.sql("""
                        UPDATE payments p
                        SET next_check_at = now() + make_interval(secs => LEAST(?::float8, ?::float8 * power(2, p.recovery_attempts))),
                            recovery_attempts = p.recovery_attempts + 1
                        WHERE p.id IN (SELECT id FROM payments
                                       WHERE state = 'PENDING' AND type = 'OUTWARD' AND next_check_at <= now()
                                       ORDER BY next_check_at
                                       LIMIT ?
                                       FOR UPDATE SKIP LOCKED)
                        RETURNING p.id, p.rrn, EXTRACT(EPOCH FROM now() - p.created_at)::float8 AS age_seconds,
                                  p.recovery_attempts""")
                // Longest wait, first wait, and how many to take. The wait doubles after every try.
                .param(seconds(backoffMax)).param(seconds(backoffBase)).param(limit)
                // Turn each database row (rs) into a Java object.
                .query((rs, n) -> new DuePayment(rs.getObject("id", UUID.class), rs.getString("rrn"),
                        // How old the payment is, and how often we already asked.
                        rs.getDouble("age_seconds"), rs.getInt("recovery_attempts")))
                // Collect all the rows into a list.
                .list();
    }

    /** Adds one row to the append-only state history. fromState is null when the payment is created. */
    public void insertTransition(UUID paymentId, PaymentState fromState, PaymentState toState, String reason) {
        // History is only ever added to, never changed. It shows how the payment got to its state.
        sql.sql("INSERT INTO payment_transitions (id, payment_id, from_state, to_state, reason) VALUES (?, ?, ?, ?, ?)")
                // A new id for the history row, and the payment it belongs to.
                .param(UUID.randomUUID()).param(paymentId)
                // from_state is empty for the first row, because the payment did not exist before.
                .param(fromState == null ? null : fromState.name()).param(toState.name()).param(reason)
                // Run it. The result is how many rows changed.
                .update();
    }

    /** One payment row, or empty. */
    public Optional<PaymentRow> findPayment(UUID id) {
        // Find a payment by our own id.
        return findWhere("id = ?", id);
    }

    /** Shared SELECT for findPayment and findByRrn. The condition is fixed text from this class, never user input. */
    private Optional<PaymentRow> findWhere(String condition, Object value) {
        // The shared query of both find methods. "where" is only ever one of our own fixed texts, never user input.
        return sql.sql("""
                        SELECT id, type, from_account, to_account, amount_paise, state, failure_reason,
                               rrn, counterparty, original_payment_id, created_at
                        FROM payments WHERE\s""" + condition) // \s keeps the space: text blocks drop trailing spaces.
                // Fill the ? marks in order. Values travel apart from the SQL text, so they can never act as SQL (no SQL injection).
                .param(value)
                // Turn each database row (rs) into a Java object.
                .query((rs, n) -> new PaymentRow(
                        // Read the columns by name into the record.
                        rs.getObject("id", UUID.class), rs.getString("type"),
                        rs.getObject("from_account", UUID.class), rs.getObject("to_account", UUID.class),
                        rs.getLong("amount_paise"), PaymentState.valueOf(rs.getString("state")),
                        rs.getString("failure_reason"), rs.getString("rrn"), rs.getString("counterparty"),
                        rs.getObject("original_payment_id", UUID.class), rs.getObject("created_at", OffsetDateTime.class)))
                // Zero or one row. Optional forces the caller to think about "not found".
                .optional();
    }
}
