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

    private final JdbcClient sql;

    public PaymentRepository(JdbcClient sql) {
        this.sql = sql;
    }

    /**
     * Tries to claim an idempotency key. Returns true if THIS request is the first with the key.
     * CAREFUL: ON CONFLICT DO NOTHING lets Postgres pick exactly one winner (H4). If another
     * transaction holds the same key but has not committed, this statement WAITS for it, then
     * returns "not claimed" if it committed, or claims the key if it rolled back.
     */
    public boolean claimKey(String key, String requestHash) {
        int inserted = sql.sql("INSERT INTO idempotency_keys (key, request_hash) VALUES (?, ?) ON CONFLICT (key) DO NOTHING")
                .param(key).param(requestHash).update();
        return inserted == 1; // 1 row = we won; 0 rows = someone already has it.
    }

    /** Reads a key someone else already claimed. */
    public Optional<KeyRecord> findKey(String key) {
        return sql.sql("SELECT request_hash, payment_id, response_body::text AS body FROM idempotency_keys WHERE key = ?")
                .param(key)
                .query((rs, n) -> new KeyRecord(rs.getString("request_hash"), rs.getObject("payment_id", UUID.class),
                        rs.getString("body")))
                .optional();
    }

    /** Saves the final response for a key, so retries get exactly the same answer. */
    public void completeKey(String key, UUID paymentId, int httpStatus, String responseJson) {
        sql.sql("""
                        UPDATE idempotency_keys
                        SET payment_id = ?, response_status = ?, response_body = ?::jsonb, completed_at = now()
                        WHERE key = ?""")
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
        Map<UUID, LockedAccount> locked = new LinkedHashMap<>();
        sql.sql("SELECT id, status, balance_paise FROM hawk_lock_accounts(?, ?)")
                .param(first).param(second)
                .query((rs, n) -> new LockedAccount(rs.getObject("id", UUID.class), rs.getString("status"), rs.getLong("balance_paise")))
                .list()
                .forEach(acc -> locked.put(acc.id(), acc)); // Keep them by id for easy lookup.
        return locked;
    }

    /** Saves a new on-us payment. The V3 trigger refuses any start state other than PENDING, POSTED or FAILED (H8). */
    public void insertPayment(UUID id, String type, UUID from, UUID to, Money amount, PaymentState state, String failureReason) {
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
                              String failureReason, String rrn, String counterparty, UUID originalId,
                              Duration checkAfter) {
        sql.sql("""
                        INSERT INTO payments (id, type, from_account, to_account, amount_paise, state, failure_reason,
                                              rrn, counterparty, original_payment_id, next_check_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                                CASE WHEN ?::float8 IS NULL THEN NULL ELSE now() + make_interval(secs => ?::float8) END)""")
                .param(id).param(type).param(from).param(to).param(amount.paise()).param(state.name()).param(failureReason)
                .param(rrn).param(counterparty).param(originalId)
                .param(seconds(checkAfter)).param(seconds(checkAfter)) // Same value twice: once for the NULL test, once for the time.
                .update();
    }

    /** A Duration as decimal seconds for SQL, or null. */
    private static Double seconds(Duration d) {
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
        int changed = sql.sql("""
                        UPDATE payments
                        SET state = ?, failure_reason = COALESCE(?, failure_reason), next_check_at = NULL
                        WHERE id = ? AND state = ?""")
                .param(to.name()).param(reason).param(id).param(from.name())
                .update();
        return changed == 1;
    }

    /** The payment with this network reference, or empty. */
    public Optional<PaymentRow> findByRrn(String rrn) {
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
                .param(seconds(backoffMax)).param(seconds(backoffBase)).param(limit)
                .query((rs, n) -> new DuePayment(rs.getObject("id", UUID.class), rs.getString("rrn"),
                        rs.getDouble("age_seconds"), rs.getInt("recovery_attempts")))
                .list();
    }

    /** Adds one row to the append-only state history. fromState is null when the payment is created. */
    public void insertTransition(UUID paymentId, PaymentState fromState, PaymentState toState, String reason) {
        sql.sql("INSERT INTO payment_transitions (id, payment_id, from_state, to_state, reason) VALUES (?, ?, ?, ?, ?)")
                .param(UUID.randomUUID()).param(paymentId)
                .param(fromState == null ? null : fromState.name()).param(toState.name()).param(reason)
                .update();
    }

    /** One payment row, or empty. */
    public Optional<PaymentRow> findPayment(UUID id) {
        return findWhere("id = ?", id);
    }

    /** Shared SELECT for findPayment and findByRrn. The condition is fixed text from this class, never user input. */
    private Optional<PaymentRow> findWhere(String condition, Object value) {
        return sql.sql("""
                        SELECT id, type, from_account, to_account, amount_paise, state, failure_reason,
                               rrn, counterparty, original_payment_id, created_at
                        FROM payments WHERE\s""" + condition) // \s keeps the space: text blocks drop trailing spaces.
                .param(value)
                .query((rs, n) -> new PaymentRow(
                        rs.getObject("id", UUID.class), rs.getString("type"),
                        rs.getObject("from_account", UUID.class), rs.getObject("to_account", UUID.class),
                        rs.getLong("amount_paise"), PaymentState.valueOf(rs.getString("state")),
                        rs.getString("failure_reason"), rs.getString("rrn"), rs.getString("counterparty"),
                        rs.getObject("original_payment_id", UUID.class), rs.getObject("created_at", OffsetDateTime.class)))
                .optional();
    }
}
