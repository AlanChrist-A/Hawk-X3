/*
 * LeastPrivilegeTest.java - proves the app's own login (hawk_ledger) cannot get around the guards.
 *
 * What it proves: Phase 1 found that a table OWNER could switch triggers off. The app
 *   therefore connects as hawk_ledger (created in V3), which owns nothing. This test
 *   tries the dangerous moves as that login and expects Postgres to say no.
 * Who uses it: ./mvnw test. The autowired JdbcClient uses Spring's normal datasource = hawk_ledger.
 */
package com.hawkx3.ledger.db;

import com.hawkx3.ledger.LedgerSpringTest;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.jdbc.core.simple.JdbcClient;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class LeastPrivilegeTest {

    @Autowired JdbcClient app; // SQL as the limited app login.

    @Test
    void appRunsAsTheLimitedLogin() {
        String who = app.sql("SELECT current_user").query(String.class).single(); // Which login are we?
        assertThat(who).isEqualTo("hawk_ledger"); // Not the owner, not a superuser.
    }

    @Test
    void appCannotEditDeleteOrEmptyHistory() {
        // This login must not be allowed to do this.
        refused("UPDATE ledger_entries SET amount_paise = 1");
        refused("DELETE FROM ledger_entries");
        refused("TRUNCATE ledger_entries");
        refused("DELETE FROM journals");
        refused("DELETE FROM payments");
        refused("DELETE FROM payment_transitions");
        refused("DELETE FROM idempotency_keys");
    }

    @Test
    void appCannotTouchBalancesDirectly() {
        refused("UPDATE account_balances SET balance_paise = 99999999"); // Only the SECURITY DEFINER trigger may.
    }

    @Test
    void appCannotSwitchOffTheGuards() {
        refused("ALTER TABLE ledger_entries DISABLE TRIGGER ALL"); // Only the owner may alter a table.
        refused("SET session_replication_role = replica"); // This setting skips triggers; superuser only.
        refused("DROP TRIGGER ledger_entries_append_only ON ledger_entries");
        refused("CREATE TABLE sneaky (id int)"); // No new objects in the schema either.
    }

    /**
     * Runs one statement and expects a PERMISSION error, not just any error.
     * Postgres words it as "permission denied ..." for missing grants and
     * "must be owner of ..." for table changes only the owner may make.
     */
    private void refused(String statement) {
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> app.sql(statement).update())
                .as(statement)
                .satisfies(e -> {
                    StringBuilder all = new StringBuilder(); // Every message in the cause chain.
                    for (Throwable t = e; t != null; t = t.getCause()) all.append(t.getMessage()).append(" | ");
                    assertThat(all.toString()).containsAnyOf("permission denied", "must be owner");
                });
    }
}
