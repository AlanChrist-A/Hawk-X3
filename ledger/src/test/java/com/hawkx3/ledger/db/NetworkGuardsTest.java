/*
 * NetworkGuardsTest.java - attacks the Phase 3 database rules directly with SQL, as the OWNER.
 *
 * What it proves: even code that skips Java entirely cannot save a mis-shaped network
 *   payment, reuse an RRN (H5), or change a payment's outside party (H8). And the ledger's
 *   own login cannot even connect to the switch's truth database.
 */
package com.hawkx3.ledger.db;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.TestcontainersConfiguration.OwnerDb;
import com.hawkx3.ledger.service.AccountService;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.testcontainers.postgresql.PostgreSQLContainer;

import java.sql.DriverManager; // Opens one plain JDBC connection.
import java.sql.SQLException;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class NetworkGuardsTest {

    @Autowired OwnerDb owner; // Owner rights: the strongest attacker short of a superuser trick.
    @Autowired AccountService accounts;
    @Autowired PostgreSQLContainer pg; // To build a connection to the switch database.
    @Value("${spring.datasource.username}") String appUser; // hawk_ledger.
    @Value("${spring.datasource.password}") String appPassword;

    private UUID customer() {
        return accounts.open("guard test", "CUSTOMER", 10_000).id();
    }

    /** Inserts a payment row with the given shape. */
    private void insert(JdbcClient sql, String type, UUID from, UUID to, String rrn, String counterparty) {
        sql.sql("INSERT INTO payments (id, type, from_account, to_account, amount_paise, state, rrn, counterparty) VALUES (?, ?, ?, ?, 100, 'POSTED', ?, ?)")
                .param(UUID.randomUUID()).param(type).param(from).param(to).param(rrn).param(counterparty).update();
    }

    @Test
    void networkPaymentsMustHaveTheirShape() {
        JdbcClient sql = owner.sql();
        // A new customer for this test only.
        UUID a = customer();
        UUID b = customer();
        assertThatThrownBy(() -> insert(sql, "OUTWARD", a, null, "R-" + UUID.randomUUID(), null)) // No payee VPA.
                .hasMessageContaining("outward_shape");
        assertThatThrownBy(() -> insert(sql, "OUTWARD", a, null, null, "x@bank")) // No RRN.
                .hasMessageContaining("rrn_only_for_network");
        assertThatThrownBy(() -> insert(sql, "INWARD", a, b, "R-" + UUID.randomUUID(), "x@bank")) // Inward with a Hawk sender.
                .hasMessageContaining("inward_shape");
        assertThatThrownBy(() -> insert(sql, "ON_US", a, b, "R-" + UUID.randomUUID(), null)) // On-us with an RRN.
                .hasMessageContaining("rrn_only_for_network");
    }

    @Test
    void anRrnCanBeUsedOnlyOnce() {
        JdbcClient sql = owner.sql();
        // A new customer for this test only.
        UUID b = customer();
        String rrn = "R-" + UUID.randomUUID();
        insert(sql, "INWARD", null, b, rrn, "x@bank");
        assertThatThrownBy(() -> insert(sql, "INWARD", null, b, rrn, "x@bank")) // H5.
                .hasMessageContaining("payments_rrn_key");
    }

    @Test
    void theOutsidePartyCanNeverChange() {
        JdbcClient sql = owner.sql();
        // A new customer for this test only.
        UUID b = customer();
        String rrn = "R-" + UUID.randomUUID();
        insert(sql, "INWARD", null, b, rrn, "x@bank");
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> sql.sql("UPDATE payments SET counterparty = 'thief@bank' WHERE rrn = ?").param(rrn).update())
                .hasMessageContaining("H8 violated"); // H8: facts are frozen.
    }

    @Test
    void theLedgerLoginCannotOpenTheSwitchTruth() {
        String switchUrl = pg.getJdbcUrl().replace("/" + pg.getDatabaseName(), "/switch_sim"); // Same server, switch database.
        assertThatThrownBy(() -> DriverManager.getConnection(switchUrl, appUser, appPassword).close())
                // It must be this kind of error.
                .isInstanceOf(SQLException.class)
                // And it must fail for the right reason.
                .hasMessageContaining("permission denied for database");
        assertThat(appUser).isEqualTo("hawk_ledger"); // Sanity: we really tried as the app login.
    }
}
