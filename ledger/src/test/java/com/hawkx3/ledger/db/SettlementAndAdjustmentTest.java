/*
 * SettlementAndAdjustmentTest.java - Phase 5 database and API checks for settlement and adjustments.
 *
 * What it proves:
 *   - POST /internal/settlement/post writes one balanced SETTLEMENT journal and a posting row
 *   - repeating the same call returns the SAME journal (alreadyPosted = true), nothing new
 *   - a different file or different totals for a settled cycle -> 409, and one file cannot settle two cycles
 *   - POST /internal/adjustments writes DR/CR with suspense, needs a real reason, repeats safely
 *   - settlement_postings and adjustments cannot be edited, even by the owner (append-only)
 *   - the recon login (hawk_recon) can READ the ledger but cannot write a single ledger row
 * What it does NOT cover: matching and break detection. Those are Python
 *   (tests/recon and src/hawk/phase5/recon_test.py).
 */
package com.hawkx3.ledger.db;

import com.hawkx3.ledger.LedgerSpringTest;
import com.hawkx3.ledger.TestcontainersConfiguration.OwnerDb;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;

import java.security.SecureRandom;
import java.util.HexFormat;
import java.util.UUID;
import java.util.concurrent.ThreadLocalRandom;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

// Start the whole ledger with a real Postgres in Docker (see LedgerSpringTest).
@LedgerSpringTest
class SettlementAndAdjustmentTest {

    @Autowired MockMvc mvc; // Calls the HTTP API inside the test.
    @Autowired OwnerDb owner; // SQL as the table owner.

    /** A random cycle number, so tests sharing one database never collide. */
    private static int newCycle() {
        return ThreadLocalRandom.current().nextInt(1_000, 1_000_000_000);
    }

    /** A random fake SHA-256 (64 hex characters). */
    private static String newSha() {
        byte[] b = new byte[32];
        new SecureRandom().nextBytes(b);
        return HexFormat.of().formatHex(b);
    }

    private static String settleBody(int cycle, String sha, long mo, long mi, long fo, long fi) {
        return """
                {"cycle": %d, "fileSha256": "%s", "matchedOutwardPaise": %d, "matchedInwardPaise": %d,
                 "fileOutwardPaise": %d, "fileInwardPaise": %d}""".formatted(cycle, sha, mo, mi, fo, fi);
    }

    private static String adjustBody(String ref, String debit, String credit, long amount, String reason) {
        return """
                {"reference": "%s", "rrn": "RRNTEST1", "breakType": "UNKNOWN_SETTLEMENT", "debitCode": "%s",
                 "creditCode": "%s", "amountPaise": %d, "reason": "%s"}""".formatted(ref, debit, credit, amount, reason);
    }

    @Test
    void settlementPostsOnceAndRepeatsSafely() throws Exception {
        int cycle = newCycle();
        String sha = newSha();
        String body = settleBody(cycle, sha, 10_000, 7_000, 10_500, 7_000);
        // First call: a new journal.
        String first = mvc.perform(post("/internal/settlement/post").contentType(MediaType.APPLICATION_JSON).content(body))
                // 200 = it worked.
                .andExpect(status().isOk())
                // Look into the JSON answer: this field must have exactly this value.
                .andExpect(jsonPath("$.alreadyPosted").value(false))
                // Keep the text of the answer for the next steps.
                .andReturn().getResponse().getContentAsString();
        UUID journalId = UUID.fromString(first.replaceAll(".*\"journalId\":\"([^\"]+)\".*", "$1")); // Pull the id out of the JSON.
        // The journal's lines: 4 lines, balanced, suspense debited by 500.
        var sql = owner.sql();
        assertThat(sql.sql("SELECT count(*) FROM ledger_entries WHERE journal_id = ?").param(journalId).query(Long.class).single()).isEqualTo(4);
        assertThat(sql.sql("""
                SELECT sum(CASE side WHEN 'D' THEN amount_paise ELSE -amount_paise END) FROM ledger_entries WHERE journal_id = ?""")
                .param(journalId).query(Long.class).single()).isZero(); // H1.
        assertThat(sql.sql("""
                SELECT amount_paise FROM ledger_entries WHERE journal_id = ? AND side = 'D'
                AND account_id = '00000000-0000-0000-0000-000000001900'""").param(journalId).query(Long.class).single()).isEqualTo(500);
        // Second identical call: same journal, nothing new.
        mvc.perform(post("/internal/settlement/post").contentType(MediaType.APPLICATION_JSON).content(body))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.alreadyPosted").value(true))
                .andExpect(jsonPath("$.journalId").value(journalId.toString()));
        assertThat(sql.sql("SELECT count(*) FROM settlement_postings WHERE cycle = ?").param(cycle).query(Long.class).single()).isEqualTo(1);
        // Same cycle, different totals: refused.
        mvc.perform(post("/internal/settlement/post").contentType(MediaType.APPLICATION_JSON)
                        .content(settleBody(cycle, sha, 10_000, 7_000, 10_600, 7_000)))
                // 409 = this clashes with something already saved.
                .andExpect(status().isConflict());
        // Same file, another cycle: refused.
        mvc.perform(post("/internal/settlement/post").contentType(MediaType.APPLICATION_JSON)
                        .content(settleBody(newCycle(), sha, 10_000, 7_000, 10_500, 7_000)))
                .andExpect(status().isConflict());
        // Matched more than the file: refused as bad input.
        mvc.perform(post("/internal/settlement/post").contentType(MediaType.APPLICATION_JSON)
                        .content(settleBody(newCycle(), newSha(), 20_000, 0, 10_000, 0)))
                // 400 = the request itself is wrong.
                .andExpect(status().isBadRequest());
    }

    @Test
    void adjustmentNeedsSuspenseAndAReasonAndRepeatsSafely() throws Exception {
        String ref = "TEST-" + UUID.randomUUID();
        String body = adjustBody(ref, "5100", "1900", 500, "Network confirmed the extra line was its own error; written off.");
        mvc.perform(post("/internal/adjustments").contentType(MediaType.APPLICATION_JSON).content(body))
                // 200 = it worked.
                .andExpect(status().isOk()).andExpect(jsonPath("$.alreadyPosted").value(false));
        mvc.perform(post("/internal/adjustments").contentType(MediaType.APPLICATION_JSON).content(body))
                .andExpect(status().isOk()).andExpect(jsonPath("$.alreadyPosted").value(true)); // Safe repeat.
        // Same reference, different amount: refused.
        mvc.perform(post("/internal/adjustments").contentType(MediaType.APPLICATION_JSON)
                        .content(adjustBody(ref, "5100", "1900", 600, "Network confirmed the extra line was its own error.")))
                // 409 = this clashes with something already saved.
                .andExpect(status().isConflict());
        // No suspense side: refused.
        mvc.perform(post("/internal/adjustments").contentType(MediaType.APPLICATION_JSON)
                        .content(adjustBody("TEST-" + UUID.randomUUID(), "5100", "1000", 500, "Trying to move RBI money directly.")))
                // 400 = the request itself is wrong.
                .andExpect(status().isBadRequest());
        // Lazy reason: refused.
        mvc.perform(post("/internal/adjustments").contentType(MediaType.APPLICATION_JSON)
                        .content(adjustBody("TEST-" + UUID.randomUUID(), "5100", "1900", 500, "fix")))
                .andExpect(status().isBadRequest());
        // Exactly one row for the reference.
        assertThat(owner.sql().sql("SELECT count(*) FROM adjustments WHERE reference = ?").param(ref).query(Long.class).single()).isEqualTo(1);
    }

    @Test
    void historyTablesAreAppendOnlyEvenForTheOwner() throws Exception {
        // Make one row in each table first. Row-level triggers only fire for rows that exist
        // (found in our first run: on an empty table the DELETE "succeeded" by touching nothing).
        int cycle = newCycle();
        String ref = "TEST-" + UUID.randomUUID();
        mvc.perform(post("/internal/settlement/post").contentType(MediaType.APPLICATION_JSON)
                // 200 = it worked.
                .content(settleBody(cycle, newSha(), 100, 0, 100, 0))).andExpect(status().isOk());
        mvc.perform(post("/internal/adjustments").contentType(MediaType.APPLICATION_JSON)
                .content(adjustBody(ref, "5100", "1900", 100, "Row created only to prove it cannot be deleted."))).andExpect(status().isOk());
        var sql = owner.sql();
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> sql.sql("UPDATE settlement_postings SET file_outward = 0 WHERE cycle = ?").param(cycle).update())
                // And it must fail for the right reason.
                .hasMessageContaining("append-only");
        assertThatThrownBy(() -> sql.sql("DELETE FROM adjustments WHERE reference = ?").param(ref).update())
                .hasMessageContaining("append-only");
    }

    @Test
    void reconLoginReadsTheLedgerButCannotWriteIt() {
        var sql = owner.sql();
        // Read access to what it must check.
        for (String t : new String[]{"payments", "journals", "ledger_entries", "settlement_postings", "adjustments"}) {
            // Ask Postgres itself if this login has this right.
            assertThat(sql.sql("SELECT has_table_privilege('hawk_recon', ?, 'SELECT')").param(t).query(Boolean.class).single()).as(t).isTrue();
        }
        // CAREFUL: not one write right on the ledger (rule 9.2.1).
        for (String t : new String[]{"payments", "journals", "ledger_entries", "accounts", "account_balances",
                "settlement_postings", "adjustments", "outbox"}) {
            for (String right : new String[]{"INSERT", "UPDATE", "DELETE"}) {
                assertThat(sql.sql("SELECT has_table_privilege('hawk_recon', ?, ?)").param(t).param(right)
                        .query(Boolean.class).single()).as(right + " on " + t).isFalse();
            }
        }
        // Its own tables: it may write breaks, but imported files can only be added.
        assertThat(sql.sql("SELECT has_table_privilege('hawk_recon', 'recon.breaks', 'UPDATE')").query(Boolean.class).single()).isTrue();
        assertThat(sql.sql("SELECT has_table_privilege('hawk_recon', 'recon.settlement_files', 'UPDATE')").query(Boolean.class).single()).isFalse();
    }
}
