/*
 * JournalRecipeTest.java - checks every journal recipe in pure Java, no database.
 *
 * What it proves: each recipe debits and credits the accounts from ARCHITECTURE.md
 *   section 4.3, and every recipe balances (H1) before it ever reaches Postgres.
 */
package com.hawkx3.ledger.core;

import org.junit.jupiter.api.Test;

import java.util.List; // An ordered list of items.
import java.util.UUID; // Account IDs are UUIDs (random 128-bit IDs).

import static com.hawkx3.ledger.core.Side.CREDIT;
import static com.hawkx3.ledger.core.Side.DEBIT;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class JournalRecipeTest {

    private final UUID alice = UUID.randomUUID(); // A customer account.
    private final UUID bob = UUID.randomUUID(); // Another customer account.
    private final Money hundred = Money.ofPaise(10_000); // Rs 100.00.

    @Test
    void onUsPaymentDebitsSenderAndCreditsReceiver() {
        // Ask the recipe for its lines. No database needed.
        JournalRecipe r = JournalRecipe.onUs(alice, bob, hundred);
        assertThat(r.lines()).containsExactly( // Exactly these two lines, in this order.
                new JournalLine(alice, DEBIT, hundred), // Bank owes Alice less.
                new JournalLine(bob, CREDIT, hundred)); // Bank owes Bob more.
    }

    @Test
    void outwardPaymentMovesMoneyToClearing() {
        // Ask the recipe for its lines. No database needed.
        JournalRecipe r = JournalRecipe.outwardDebit(alice, hundred);
        assertThat(r.lines()).containsExactly(
                new JournalLine(alice, DEBIT, hundred),
                new JournalLine(SystemAccount.UPI_OUTWARD_CLEARING.id(), CREDIT, hundred)); // Now owed to the network.
    }

    @Test
    void reversalMirrorsTheOutwardDebit() {
        // Ask the recipe for its lines. No database needed.
        JournalRecipe debit = JournalRecipe.outwardDebit(alice, hundred);
        JournalRecipe reversal = JournalRecipe.outwardReversal(alice, hundred);
        for (int i = 0; i < 2; i++) { // Same accounts and amounts, opposite sides.
            assertThat(reversal.lines().get(i).accountId()).isEqualTo(debit.lines().get(1 - i).accountId());
            assertThat(reversal.lines().get(i).side()).isNotEqualTo(debit.lines().get(1 - i).side());
        }
    }

    @Test
    void everyRecipeBalances() {
        List<JournalRecipe> all = List.of( // One of each recipe.
                JournalRecipe.openingDeposit(alice, hundred),
                JournalRecipe.onUs(alice, bob, hundred),
                JournalRecipe.outwardDebit(alice, hundred),
                JournalRecipe.outwardReversal(alice, hundred),
                JournalRecipe.inwardCredit(bob, hundred),
                JournalRecipe.onUsRefund(bob, alice, hundred),
                JournalRecipe.outwardRefund(alice, hundred),
                JournalRecipe.settlement(Money.ofPaise(1_000_000), Money.ofPaise(700_000)), // We owe the net.
                JournalRecipe.settlement(Money.ofPaise(700_000), Money.ofPaise(1_000_000)), // We are owed the net.
                JournalRecipe.settlement(Money.ofPaise(500_000), Money.ofPaise(500_000))); // Exactly even.
        for (JournalRecipe r : all) {
            assertThat(r.totalDebits()).as(r.kind()).isEqualTo(r.totalCredits()); // H1 in Java.
        }
    }

    @Test
    void settlementPaysOnlyTheNet() {
        // ARCHITECTURE.md 4.3 example: Rs 10,000 out, Rs 7,000 in, only Rs 3,000 leaves the bank.
        JournalRecipe r = JournalRecipe.settlement(Money.ofPaise(1_000_000), Money.ofPaise(700_000));
        assertThat(r.lines()).containsExactly(
                new JournalLine(SystemAccount.UPI_OUTWARD_CLEARING.id(), DEBIT, Money.ofPaise(1_000_000)),
                new JournalLine(SystemAccount.UPI_INWARD_RECEIVABLE.id(), CREDIT, Money.ofPaise(700_000)),
                new JournalLine(SystemAccount.RBI_SETTLEMENT.id(), CREDIT, Money.ofPaise(300_000)));
    }

    @Test
    void refusesUnbalancedLines() {
        assertThatThrownBy(() -> new JournalRecipe("BAD", List.of( // Rs 100 debit vs Rs 99.99 credit.
                new JournalLine(alice, DEBIT, hundred),
                new JournalLine(bob, CREDIT, Money.ofPaise(9_999)))))
                // It must be this kind of error.
                .isInstanceOf(IllegalArgumentException.class)
                // And it must fail for the right reason.
                .hasMessageContaining("H1");
    }

    @Test
    void refusesPayingYourself() {
        assertThatThrownBy(() -> JournalRecipe.onUs(alice, alice, hundred)) // Same account on both sides moves nothing.
                .isInstanceOf(IllegalArgumentException.class);
    }
}
