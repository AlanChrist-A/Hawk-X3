/*
 * Money.java - an amount of money, always whole paise and always above zero.
 *
 * What this file does: wraps a long (64-bit whole number) so money can never be a
 *   decimal, zero or negative by accident. This is rule H3 on the Java side.
 * Why it exists: float/double cannot store 0.10 exactly, so totals drift. Whole paise
 *   never drift. Direction (money in or out) is shown by DEBIT/CREDIT, never by a minus sign.
 * Who uses it: JournalLine, JournalRecipe and (from Phase 2) the payment service.
 * What it uses: nothing outside plain Java. CAREFUL: core/ must not import database,
 *   HTTP or Kafka code, so the money rules stay pure and easy to test.
 * Safe to change: toString formatting. Do NOT relax the "above zero" rule.
 */
package com.hawkx3.ledger.core;

/**
 * A record = a small immutable class whose fields are set once (here: paise).
 * Java writes the constructor, equals, hashCode and the paise() getter for us.
 */
public record Money(long paise) {

    /** Compact constructor: runs every time a Money is created, so a bad value can never exist. */
    public Money {
        if (paise <= 0) { // CAREFUL: H3, zero and negative amounts are refused.
            // Zero or negative "payments" are refused. A negative one would pull money instead of sending it.
            throw new IllegalArgumentException("H3 violated: money must be above zero paise, got " + paise);
        }
    }

    /** Creates Money from whole paise. Example: ofPaise(12_550) = Rs 125.50. */
    public static Money ofPaise(long paise) {
        return new Money(paise); // The constructor above does the checking.
    }

    /** Adds two amounts. Math.addExact throws instead of silently wrapping to a negative number. */
    public Money plus(Money other) {
        return new Money(Math.addExact(paise, other.paise)); // CAREFUL: overflow must fail loudly.
    }

    /** Shows the amount for humans, e.g. "Rs 125.50". Never used for calculations. */
    @Override
    public String toString() {
        long rupees = paise / 100; // Whole rupees.
        long rest = paise % 100; // Leftover paise, 0-99.
        return "Rs " + rupees + "." + (rest < 10 ? "0" : "") + rest; // Always 2 paise digits: 5 -> "05".
    }
}
