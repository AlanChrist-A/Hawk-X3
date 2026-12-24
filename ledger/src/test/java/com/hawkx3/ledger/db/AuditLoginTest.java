/*
 * AuditLoginTest.java - Phase 6: the judge's login (hawk_audit) can read everything and write nothing.
 *
 * What it proves:
 *   - hawk_audit can SELECT every table in the public, recon and risk schemas (prove needs to see it all)
 *   - hawk_audit has NO insert, update, delete or truncate right on any of them
 *   - hawk_audit owns nothing and is not a superuser, so it cannot ALTER or DROP tables either
 * Why: `hawk prove` (src/hawk/prove) logs in as hawk_audit. A checker that could change the
 *   evidence would make every "PASSED" worthless.
 * What it does NOT cover: the checks prove makes. Those are Python (tests/prove).
 */
package com.hawkx3.ledger.db;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.TestcontainersConfiguration.OwnerDb;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class AuditLoginTest {

    @Autowired OwnerDb owner; // SQL as the table owner (only to ASK Postgres about rights).

    /** Every ordinary table in the three schemas, e.g. "public.payments", "recon.breaks". */
    private List<String> allTables() {
        return owner.sql().sql("""
                SELECT schemaname || '.' || tablename FROM pg_tables
                WHERE schemaname IN ('public', 'recon', 'risk') ORDER BY 1""").query(String.class).list();
    }

    @Test
    void readsEveryTable() {
        List<String> tables = allTables();
        assertThat(tables).contains("public.ledger_entries", "public.outbox", "recon.breaks"); // Sanity: the list is real.
        for (String t : tables) {
            // Ask Postgres itself if this login has this right.
            assertThat(owner.sql().sql("SELECT has_table_privilege('hawk_audit', ?, 'SELECT')").param(t)
                    .query(Boolean.class).single()).as("SELECT on " + t).isTrue();
        }
    }

    @Test
    void writesNothing() {
        for (String t : allTables()) {
            // CAREFUL: the heart of this phase's trust story. Not one write right, anywhere.
            for (String right : new String[]{"INSERT", "UPDATE", "DELETE", "TRUNCATE"}) {
                // Ask Postgres itself if this login has this right.
                assertThat(owner.sql().sql("SELECT has_table_privilege('hawk_audit', ?, ?)").param(t).param(right)
                        .query(Boolean.class).single()).as(right + " on " + t).isFalse();
            }
        }
    }

    /** Phase 12: the risk worker may write alerts, and nothing else. It cannot touch money or even an account's status. */
    @Test
    void riskLoginWritesOnlyItsOwnSchema() {
        for (String t : allTables()) {
            for (String right : new String[]{"INSERT", "UPDATE", "DELETE", "TRUNCATE"}) {
                boolean allowed = (t.equals("risk.alerts") && (right.equals("INSERT") || right.equals("UPDATE")))
                        || (t.equals("risk.worker") && right.equals("UPDATE"));
                // Ask Postgres itself if this login has this right.
                assertThat(owner.sql().sql("SELECT has_table_privilege('hawk_risk', ?, ?)").param(t).param(right)
                        .query(Boolean.class).single()).as("hawk_risk " + right + " on " + t).isEqualTo(allowed);
            }
        }
        assertThat(owner.sql().sql("SELECT has_column_privilege('hawk_risk', 'accounts', 'name', 'SELECT')")
                .query(Boolean.class).single()).as("the risk engine must not see names").isFalse();
    }

    @Test
    void ownsNothingAndHasNoPowers() {
        // Not a superuser, cannot create roles or databases.
        assertThat(owner.sql().sql("SELECT rolsuper OR rolcreaterole OR rolcreatedb FROM pg_roles WHERE rolname = 'hawk_audit'")
                .query(Boolean.class).single()).isFalse();
        // Owns no table (an owner could ALTER or DROP it).
        assertThat(owner.sql().sql("SELECT count(*) FROM pg_tables WHERE tableowner = 'hawk_audit'")
                .query(Long.class).single()).isZero();
    }
}
