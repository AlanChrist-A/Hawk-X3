/*
 * SettlementRecipeTest.java - pure-Java checks of the Phase 5 recipes (no database).
 *
 * What it proves:
 *   - settlementCycle() balances (H1) in every sign combination, including suspense both ways
 *   - the worked example from JournalRecipe's comment gives exactly those four lines
 *   - zero amounts are left out instead of crashing
 *   - matched money larger than the file's money is refused
 *   - an adjustment without 1900 Suspense is refused
 */
package com.hawkx3.ledger.core;

import org.junit.jupiter.api.Test;

import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class SettlementRecipeTest {

    /** The signed amount on one account: debits positive, credits negative, 0 if absent. */
    private static long signed(JournalRecipe r, SystemAccount a) {
        long total = 0;
        for (JournalLine l : r.lines()) {
            if (l.accountId().equals(a.id())) total += l.side() == Side.DEBIT ? l.amount().paise() : -l.amount().paise();
        }
        return total;
    }

    @Test
    void workedExampleGivesTheFourDocumentedLines() {
        // File: 10,500 out, 7,000 in. We could only explain 10,000 of the outward.
        JournalRecipe r = JournalRecipe.settlementCycle(10_000, 7_000, 10_500, 7_000);
        assertThat(signed(r, SystemAccount.UPI_OUTWARD_CLEARING)).isEqualTo(10_000); // DR 2200
        assertThat(signed(r, SystemAccount.UPI_INWARD_RECEIVABLE)).isEqualTo(-7_000); // CR 1200
        assertThat(signed(r, SystemAccount.RBI_SETTLEMENT)).isEqualTo(-3_500); // CR 1000: the real net left the bank.
        assertThat(signed(r, SystemAccount.RECON_SUSPENSE)).isEqualTo(500); // DR 1900: unexplained.
        assertThat(r.totalDebits()).isEqualTo(r.totalCredits()); // H1.
    }

    @Test
    void balancesInEveryDirection() {
        long[][] cases = { // matchedOut, matchedIn, fileOut, fileIn
                {10_000, 7_000, 10_000, 7_000}, // Clean: no suspense line.
                {3_000, 9_000, 3_000, 9_000}, // More came in: RBI is DEBITED.
                {0, 5_000, 0, 6_000}, // Unknown inward line: suspense is CREDITED.
                {0, 0, 400, 0}, // Nothing matched at all: everything goes to suspense.
                {5_000, 5_000, 5_000, 5_000}, // Net zero: no RBI line.
        };
        for (long[] c : cases) {
            JournalRecipe r = JournalRecipe.settlementCycle(c[0], c[1], c[2], c[3]); // The constructor already checks H1...
            assertThat(r.totalDebits()).as("case %s", java.util.Arrays.toString(c)).isEqualTo(r.totalCredits()); // ...and so do we.
            assertThat(signed(r, SystemAccount.RBI_SETTLEMENT)).isEqualTo(-(c[2] - c[3])); // RBI moves by the FILE's net.
        }
        assertThat(signed(JournalRecipe.settlementCycle(0, 5_000, 0, 6_000), SystemAccount.RECON_SUSPENSE)).isEqualTo(-1_000);
    }

    @Test
    void matchedMoreThanTheFileIsRefused() {
        // This must fail. If it works, the protection is broken.
        assertThatThrownBy(() -> JournalRecipe.settlementCycle(11_000, 0, 10_000, 0))
                // It must be this kind of error.
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("exceed");
        assertThatThrownBy(() -> JournalRecipe.settlementCycle(-1, 0, 10_000, 0))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void adjustmentMustTouchSuspense() {
        // Ask the recipe for its lines. No database needed.
        JournalRecipe ok = JournalRecipe.adjustment(SystemAccount.RECON_LOSS, SystemAccount.RECON_SUSPENSE, Money.ofPaise(500));
        assertThat(ok.kind()).isEqualTo("ADJUSTMENT");
        assertThat(signed(ok, SystemAccount.RECON_SUSPENSE)).isEqualTo(-500); // Suspense emptied by 500.
        assertThatThrownBy(() -> JournalRecipe.adjustment(SystemAccount.RECON_LOSS, SystemAccount.RBI_SETTLEMENT, Money.ofPaise(1)))
                // It must be this kind of error.
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("1900");
        assertThat(SystemAccount.byCode("5100")).isEqualTo(SystemAccount.RECON_LOSS); // Code lookup.
        assertThat(SystemAccount.RECON_GAIN.id()).isEqualTo(UUID.fromString("00000000-0000-0000-0000-000000004100")); // Matches V6 seed.
    }
}
