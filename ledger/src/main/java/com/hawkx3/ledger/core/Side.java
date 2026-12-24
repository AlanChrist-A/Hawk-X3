/*
 * Side.java - the two sides of a ledger entry: DEBIT and CREDIT.
 *
 * What this file does: names the two sides and the one-letter code stored in Postgres ('D' or 'C').
 * Why it exists: in double-entry, every amount is positive and the side says which way it goes.
 *   For a customer account (a liability: the bank owes the customer), CREDIT increases the
 *   balance and DEBIT decreases it.
 * Safe to change: no. The codes must match the CHECK (side IN ('D','C')) in V1__ledger_core.sql.
 */
package com.hawkx3.ledger.core;

public enum Side { // enum = a fixed list of named values.
    DEBIT('D'), // Stored as 'D'.
    CREDIT('C'); // Stored as 'C'.

    private final char code; // The letter saved in the database.

    Side(char code) { // Each value above calls this with its letter.
        // Remember the letter used in the database: D or C.
        this.code = code;
    }

    /** The one-letter database code. */
    public char code() {
        // The letter for the database.
        return code;
    }

    /** The other side. Used to build reversals, which mirror the original journal. */
    public Side opposite() {
        // Used to undo something: a reversal swaps debit and credit.
        return this == DEBIT ? CREDIT : DEBIT;
    }
}
