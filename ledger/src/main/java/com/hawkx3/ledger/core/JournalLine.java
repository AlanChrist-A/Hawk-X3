/*
 * JournalLine.java - one line of a journal: which account, which side, how much.
 *
 * What this file does: holds one planned ledger entry before it is written to Postgres.
 * Why it exists: recipes build lists of these, and tests can compare them exactly.
 * Safe to change: add fields only together with the ledger_entries table.
 */
package com.hawkx3.ledger.core;

import java.util.Objects; // Helper for null checks.
import java.util.UUID;

/** One planned entry. Money already guarantees the amount is above zero (H3). */
public record JournalLine(UUID accountId, Side side, Money amount) {

    public JournalLine { // Runs on every creation.
        Objects.requireNonNull(accountId, "accountId"); // Every entry must name an account.
        Objects.requireNonNull(side, "side"); // ...and a side.
        Objects.requireNonNull(amount, "amount"); // ...and an amount.
    }
}
