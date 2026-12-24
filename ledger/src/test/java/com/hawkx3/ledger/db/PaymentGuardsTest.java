/*
 * PaymentGuardsTest.java - attacks the payments tables with direct SQL as the OWNER.
 *
 * What it proves:
 *   H4  one idempotency key can exist only once
 *   H5  one network reference (RRN) can be used only once
 *   H8  a payment can only make the state moves in ARCHITECTURE.md 5.4, and its
 *       amount, accounts and type can never change after it is created
 *   History: payment_transitions is append-only, and payments cannot be deleted.
 */
package com.hawkx3.ledger.db;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.TestcontainersConfiguration.OwnerDb;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.jdbc.core.simple.JdbcClient;

import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class PaymentGuardsTest {

    @Autowired OwnerDb owner;
    JdbcClient sql; // Owner-level SQL.
    UUID a; // Two customer accounts used by every test.
    UUID b;

    // Runs before every single test.
    @BeforeEach
    void setUp() {
        sql = owner.sql();
        a = customer();
        b = customer();
    }

    private UUID customer() {
        // A new random id.
        UUID id = UUID.randomUUID();
        sql.sql("INSERT INTO accounts (id, name, kind, normal_side) VALUES (?, 't', 'CUSTOMER', 'C')").param(id).update();
        sql.sql("INSERT INTO account_balances (account_id) VALUES (?)").param(id).update();
        return id;
    }

    /** Inserts an on-us payment row directly and returns its id. */
    private UUID payment(String state, String reason) {
        UUID id = UUID.randomUUID();
        sql.sql("INSERT INTO payments (id, type, from_account, to_account, amount_paise, state, failure_reason) "
                        + "VALUES (?, 'ON_US', ?, ?, 500, ?, ?)")
                .param(id).param(a).param(b).param(state).param(reason).update();
        return id;
    }

    private void setState(UUID id, String state) {
        sql.sql("UPDATE payments SET state = ? WHERE id = ?").param(state).param(id).update();
    }

    private String state(UUID id) {
        return sql.sql("SELECT state FROM payments WHERE id = ?").param(id).query(String.class).single();
    }

    @Test
    void h8_newPaymentsStartOnlyAsPendingPostedOrFailed() {
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> payment("REVERSED", null)).hasStackTraceContaining("H8");
        assertThatThrownBy(() -> payment("REFUNDED", null)).hasStackTraceContaining("H8");
        assertThat(state(payment("PENDING", null))).isEqualTo("PENDING");
    }

    @Test
    void h8_allowedMovesWork() {
        UUID p = payment("PENDING", null);
        setState(p, "POSTED"); // Network said yes.
        setState(p, "REFUNDED"); // Then it was returned.
        assertThat(state(p)).isEqualTo("REFUNDED");
        UUID q = payment("PENDING", null);
        setState(q, "REVERSED");
        assertThat(state(q)).isEqualTo("REVERSED");
    }

    @Test
    void h8_forbiddenMovesAreRefused() {
        UUID posted = payment("POSTED", null);
        assertThatThrownBy(() -> setState(posted, "PENDING")).hasStackTraceContaining("H8"); // Backwards.
        assertThatThrownBy(() -> setState(posted, "REVERSED")).hasStackTraceContaining("H8"); // Must be a refund.
        UUID pending = payment("PENDING", null);
        assertThatThrownBy(() -> setState(pending, "FAILED")).hasStackTraceContaining("H8"); // Money already moved.
        UUID failed = payment("FAILED", "INSUFFICIENT_FUNDS");
        assertThatThrownBy(() -> setState(failed, "POSTED")).hasStackTraceContaining("H8"); // Final state.
    }

    @Test
    void h8_paymentFactsNeverChange() {
        UUID p = payment("PENDING", null);
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> sql.sql("UPDATE payments SET amount_paise = 1 WHERE id = ?").param(p).update())
                // And it must fail for the right reason.
                .hasStackTraceContaining("H8");
        assertThatThrownBy(() -> sql.sql("UPDATE payments SET to_account = from_account WHERE id = ?").param(p).update())
                .hasStackTraceContaining("H8");
        assertThatThrownBy(() -> sql.sql("UPDATE payments SET type = 'OUTWARD' WHERE id = ?").param(p).update())
                .hasStackTraceContaining("H8");
    }

    @Test
    void failedPaymentNeedsAReason() {
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> payment("FAILED", null)).hasStackTraceContaining("failed_needs_reason");
    }

    @Test
    void paymentsAndTheirHistoryCannotBeDeleted() {
        UUID p = payment("POSTED", null);
        sql.sql("INSERT INTO payment_transitions (id, payment_id, to_state, reason) VALUES (?, ?, 'POSTED', 'test')")
                .param(UUID.randomUUID()).param(p).update();
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> sql.sql("DELETE FROM payments WHERE id = ?").param(p).update()).hasStackTraceContaining("H2");
        assertThatThrownBy(() -> sql.sql("UPDATE payment_transitions SET reason = 'x'").update()).hasStackTraceContaining("H2");
        assertThatThrownBy(() -> sql.sql("DELETE FROM payment_transitions").update()).hasStackTraceContaining("H2");
    }

    @Test
    void h4_h5_keysAndRrnsAreUnique() {
        sql.sql("INSERT INTO idempotency_keys (key, request_hash) VALUES ('k-dup', 'h')").update();
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> sql.sql("INSERT INTO idempotency_keys (key, request_hash) VALUES ('k-dup', 'h')").update())
                .hasStackTraceContaining("idempotency_keys_pkey"); // H4: the primary key refuses a second copy.
        // Since Phase 3 (V4) only network payments carry an RRN, so H5 is tested with inward payments.
        String rrn = "RRN-" + UUID.randomUUID();
        String inward = "INSERT INTO payments (id, type, to_account, amount_paise, state, rrn, counterparty) "
                + "VALUES (?, 'INWARD', ?, 500, 'POSTED', ?, 'x@bank')";
        sql.sql(inward).param(UUID.randomUUID()).param(b).param(rrn).update(); // First use of the reference.
        assertThatThrownBy(() -> sql.sql(inward).param(UUID.randomUUID()).param(b).param(rrn).update())
                .hasStackTraceContaining("payments_rrn_key"); // H5: unique index.
        UUID onUs = payment("PENDING", null); // And an on-us payment may never get one at all (V4).
        assertThatThrownBy(() -> sql.sql("UPDATE payments SET rrn = 'RRN-X' WHERE id = ?").param(onUs).update())
                // And it must fail for the right reason.
                .hasStackTraceContaining("rrn_only_for_network");
    }
}
