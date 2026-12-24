/*
 * JournalRecipe.java - the double-entry "recipes" for every business event (ARCHITECTURE.md 4.3).
 *
 * What this file does: for each kind of money movement, says exactly which accounts are
 *   debited and credited. Every recipe is checked to balance (H1) the moment it is built.
 * Why it exists: keeping all recipes in ONE pure-Java file makes them easy to read, test
 *   and explain in an interview. The service (Phase 2) only picks a recipe and saves it.
 * Defence in depth: Postgres checks H1 again at COMMIT (V2__ledger_guards.sql), so even a
 *   bug here, or SQL that skips Java entirely, cannot save an unbalanced journal.
 * Safe to change: add new recipes. Changing an existing recipe changes accounting, so
 *   update ARCHITECTURE.md 4.3 and JournalRecipeTest in the same edit.
 */
package com.hawkx3.ledger.core;

import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

import static com.hawkx3.ledger.core.Side.CREDIT;
import static com.hawkx3.ledger.core.Side.DEBIT;

/** kind = the journal's label (stored in journals.kind); lines = its entries. */
public record JournalRecipe(String kind, List<JournalLine> lines) {

    public JournalRecipe { // Runs on every creation, including the factories below.
        lines = List.copyOf(lines); // Immutable copy, so nobody can add an unbalanced line later.
        if (lines.size() < 2) { // Double-entry needs at least one debit and one credit.
            // Stop here: a journal that breaks the rule must never exist, not even in memory.
            throw new IllegalArgumentException("H1 violated: a journal needs at least 2 lines, got " + lines.size());
        }
        long debits = sum(lines, DEBIT); // Total of debit lines.
        long credits = sum(lines, CREDIT); // Total of credit lines.
        if (debits != credits) { // CAREFUL: H1, the core rule of double-entry.
            // The message shows both totals, so the bug is easy to find.
            throw new IllegalArgumentException("H1 violated: " + kind + " debits " + debits + " != credits " + credits);
        }
    }

    /** Adds up one side. Math.addExact fails loudly on overflow instead of wrapping. */
    private static long sum(List<JournalLine> lines, Side side) {
        // Whole paise, starting from zero.
        long total = 0;
        // Walk over every line of the journal...
        for (JournalLine l : lines) {
            // ...and add only the lines of the side we were asked for.
            if (l.side() == side) total = Math.addExact(total, l.amount().paise());
        }
        // The total of that side, in paise.
        return total;
    }

    public long totalDebits() { return sum(lines, DEBIT); } // Used by tests and reports.

    // The credit total. By rule H1 it is always equal to the debit total.
    public long totalCredits() { return sum(lines, CREDIT); }

    /** Shared builder for the common two-line recipe: debit one account, credit another. */
    private static JournalRecipe pair(String kind, UUID debitAccount, UUID creditAccount, Money amount) {
        if (debitAccount.equals(creditAccount)) { // Moving money to the same account changes nothing.
            // Paying yourself would look like a movement but change nothing.
            throw new IllegalArgumentException(kind + ": debit and credit account must differ");
        }
        // Exactly two lines with the same amount, so the two sides are always equal.
        return new JournalRecipe(kind, List.of(
                new JournalLine(debitAccount, DEBIT, amount),
                new JournalLine(creditAccount, CREDIT, amount)));
    }

    // ---- The recipes. Comments show DR (debit) and CR (credit). Customer and merchant accounts are liabilities.

    /** Simulated opening deposit. DR 1000 RBI Settlement, CR customer. */
    public static JournalRecipe openingDeposit(UUID customer, Money amount) {
        // The bank's own cash at RBI goes up (DR); what we owe the customer goes up (CR).
        return pair("OPENING_DEPOSIT", SystemAccount.RBI_SETTLEMENT.id(), customer, amount);
    }

    /** Payment inside our bank. DR sender, CR receiver. */
    public static JournalRecipe onUs(UUID sender, UUID receiver, Money amount) {
        // DR sender: we owe them less. CR receiver: we owe them more. No money leaves the bank.
        return pair("ON_US", sender, receiver, amount);
    }

    /** Outward UPI payment, first step. DR sender, CR 2200 Outward Clearing (now owed to the network). */
    public static JournalRecipe outwardDebit(UUID sender, Money amount) {
        // The customer's money is taken now and parked in 2200 until the network settles.
        return pair("OUTWARD_DEBIT", sender, SystemAccount.UPI_OUTWARD_CLEARING.id(), amount);
    }

    /** Outward payment reversed: the exact mirror. DR 2200 Outward Clearing, CR sender. */
    public static JournalRecipe outwardReversal(UUID sender, Money amount) {
        // The exact opposite of outwardDebit: the payment failed, so the customer gets it back.
        return pair("OUTWARD_REVERSAL", SystemAccount.UPI_OUTWARD_CLEARING.id(), sender, amount);
    }

    /** Inward UPI payment. DR 1200 Inward Receivable (the other bank owes us), CR receiver. */
    public static JournalRecipe inwardCredit(UUID receiver, Money amount) {
        // The other bank owes us this (1200) until settlement; our customer has it already.
        return pair("INWARD_CREDIT", SystemAccount.UPI_INWARD_RECEIVABLE.id(), receiver, amount);
    }

    /** Refund inside our bank. DR merchant, CR customer. */
    public static JournalRecipe onUsRefund(UUID merchant, UUID customer, Money amount) {
        // The original receiver pays the original sender back.
        return pair("ON_US_REFUND", merchant, customer, amount);
    }

    /**
     * Refund of an outward payment. It arrives as a new inward payment with its own RRN,
     * linked to the original. DR 1200 Inward Receivable, CR original sender.
     */
    public static JournalRecipe outwardRefund(UUID originalSender, Money amount) {
        // A refund arrives like any inward payment: the network owes us, our customer is credited.
        return pair("OUTWARD_REFUND", SystemAccount.UPI_INWARD_RECEIVABLE.id(), originalSender, amount);
    }

    /**
     * Settlement with the network for one cycle. Only the NET amount moves at the central bank.
     * Example: Rs 10,000 out, Rs 7,000 in ->
     *   DR 2200 Outward Clearing 10,000 / CR 1200 Inward Receivable 7,000 / CR 1000 RBI 3,000.
     * If more came in than went out, the net is a DEBIT to 1000 instead (money arrives at RBI).
     */
    public static JournalRecipe settlement(Money outwardTotal, Money inwardTotal) {
        // The lines are collected here one by one.
        List<JournalLine> lines = new ArrayList<>();
        lines.add(new JournalLine(SystemAccount.UPI_OUTWARD_CLEARING.id(), DEBIT, outwardTotal)); // Clear what we owed.
        lines.add(new JournalLine(SystemAccount.UPI_INWARD_RECEIVABLE.id(), CREDIT, inwardTotal)); // Clear what we were owed.
        long net = outwardTotal.paise() - inwardTotal.paise(); // Positive = we pay out; negative = we receive.
        if (net > 0) { // We owed more: money leaves our RBI account.
            // CREDIT on an asset account means it goes down: we paid.
            lines.add(new JournalLine(SystemAccount.RBI_SETTLEMENT.id(), CREDIT, Money.ofPaise(net)));
        } else if (net < 0) { // We were owed more: money arrives in our RBI account.
            // DEBIT on an asset account means it goes up: we received. -net makes the amount positive.
            lines.add(new JournalLine(SystemAccount.RBI_SETTLEMENT.id(), DEBIT, Money.ofPaise(-net)));
        } // net == 0: no RBI line, because Money cannot be zero and nothing moves.
        // The constructor checks once more that debits equal credits.
        return new JournalRecipe("SETTLEMENT", lines);
    }

    /**
     * Phase 5: settlement of one cycle WITH reconciliation results (ARCHITECTURE.md 9).
     *
     * The network's file says what really moved at the central bank (fileOut / fileIn).
     * Reconciliation says how much of that it could match to our own payments (matchedOut /
     * matchedIn). Only matched money may clear our clearing accounts. Anything in the file we
     * could not explain goes to 1900 Suspense until a person investigates it.
     *
     *   DR 2200 Outward Clearing   matchedOut          (we no longer owe the network this)
     *   CR 1200 Inward Receivable  matchedIn           (the network no longer owes us this)
     *   CR/DR 1000 RBI             fileOut - fileIn    (what REALLY moved: + = paid out, - = received)
     *   DR/CR 1900 Suspense        the difference      (unexplained file lines)
     *
     * Why it balances: suspense = (fileOut - fileIn) - (matchedOut - matchedIn), chosen exactly so
     * debits equal credits. Example: file says we paid 10,500 out, received 7,000; we can explain
     * only 10,000 of the outward. DR 2200 10,000 / CR 1200 7,000 / CR 1000 3,500 / DR 1900 500.
     * Amounts are plain longs because any of them may be zero (Money cannot be zero); zero lines are skipped.
     */
    public static JournalRecipe settlementCycle(long matchedOut, long matchedIn, long fileOut, long fileIn) {
        if (matchedOut < 0 || matchedIn < 0 || fileOut < 0 || fileIn < 0) { // Totals are never negative.
            // A negative total means the file or our matching is broken. Post nothing.
            throw new IllegalArgumentException("settlement totals must not be negative");
        }
        if (matchedOut > fileOut || matchedIn > fileIn) { // Matched lines are a part of the file's lines.
            // We cannot match more money than the file contains.
            throw new IllegalArgumentException("matched totals cannot exceed the file's totals");
        }
        List<JournalLine> lines = new ArrayList<>(); // Built line by line; zero amounts are left out.
        addLine(lines, SystemAccount.UPI_OUTWARD_CLEARING.id(), DEBIT, matchedOut); // Clear what we owed.
        addLine(lines, SystemAccount.UPI_INWARD_RECEIVABLE.id(), CREDIT, matchedIn); // Clear what we were owed.
        long net = fileOut - fileIn; // What really moved at RBI. Positive = money left our RBI account.
        addSigned(lines, SystemAccount.RBI_SETTLEMENT.id(), -net); // RBI is an asset: paying out is a CREDIT, so flip the sign.
        long suspense = net - (matchedOut - matchedIn); // The part of the real movement we cannot explain.
        addSigned(lines, SystemAccount.RECON_SUSPENSE.id(), suspense); // Positive = DEBIT suspense (we paid more than we can explain).
        return new JournalRecipe("SETTLEMENT", lines); // The constructor checks H1 (debits == credits).
    }

    /**
     * Phase 5: a correction for a reconciliation break (rule 9.2.5: fixes are NEW journals).
     * Example write-off of an unexplained 500 paid out: DR 5100 Recon Loss / CR 1900 Suspense.
     * CAREFUL: one side must be 1900 Suspense. Adjustments move unexplained money in or out of
     * suspense; they never touch a customer's account (that would need a real payment).
     */
    public static JournalRecipe adjustment(SystemAccount debit, SystemAccount credit, Money amount) {
        // Neither side is suspense: then this is not a correction, so refuse it.
        if (debit != SystemAccount.RECON_SUSPENSE && credit != SystemAccount.RECON_SUSPENSE) {
            // The message says exactly which account must be used.
            throw new IllegalArgumentException("an adjustment must debit or credit 1900 RECON_SUSPENSE");
        }
        return pair("ADJUSTMENT", debit.id(), credit.id(), amount); // pair() also refuses debit == credit.
    }

    /** Adds one line if the amount is above zero (Money cannot hold zero). */
    private static void addLine(List<JournalLine> lines, UUID account, Side side, long paise) {
        // Zero means "nothing on this line", so no line is added.
        if (paise > 0) lines.add(new JournalLine(account, side, Money.ofPaise(paise)));
    }

    /** Positive = DEBIT that amount, negative = CREDIT it, zero = no line. */
    private static void addSigned(List<JournalLine> lines, UUID account, long signedPaise) {
        // Above zero: a debit line.
        if (signedPaise > 0) addLine(lines, account, DEBIT, signedPaise);
        // Below zero: a credit line; the minus sign turns it into a positive amount.
        else if (signedPaise < 0) addLine(lines, account, CREDIT, -signedPaise);
    }
}
