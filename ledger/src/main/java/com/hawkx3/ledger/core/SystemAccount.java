/*
 * SystemAccount.java - the bank's own accounts from the chart of accounts (ARCHITECTURE.md 4.2).
 *
 * What this file does: gives each system account its code, a FIXED id and its normal side.
 * Why fixed ids: V1__ledger_core.sql inserts these exact rows, so Java and the database
 *   always agree without a lookup.
 * Normal side = the side that increases the balance. Assets grow with DEBIT, liabilities with CREDIT.
 * Safe to change: add a new account here AND in a new Flyway migration. Never change an existing id.
 */
package com.hawkx3.ledger.core;

import java.util.UUID;

// The bank's own accounts. The numbers are account codes, like in a real chart of accounts.
public enum SystemAccount {
    RBI_SETTLEMENT(1000, Side.DEBIT), // Asset: the bank's simulated money at the central bank.
    UPI_INWARD_RECEIVABLE(1200, Side.DEBIT), // Asset: money other banks owe us for inward credits already given.
    RECON_SUSPENSE(1900, Side.DEBIT), // Asset: temporary home for unexplained differences.
    UPI_OUTWARD_CLEARING(2200, Side.CREDIT), // Liability: taken from customers, owed to the network.
    RECON_GAIN(4100, Side.CREDIT), // Income (Phase 5): extra money we received and could not return, written off.
    RECON_LOSS(5100, Side.DEBIT); // Expense (Phase 5): money we paid out and could not recover, written off.

    private final int code; // The account number from the chart of accounts (always 4 digits).
    private final Side normalSide; // Which side increases it.
    private final UUID id; // Fixed database id.

    // code = its number; normalSide = the side that makes it grow.
    SystemAccount(int code, Side normalSide) {
        // Keep both values with the account.
        this.code = code;
        this.normalSide = normalSide;
        // Fixed id ending in the code: 1000 -> 00000000-0000-0000-0000-000000001000. Matches the V1 seed rows.
        this.id = UUID.fromString("00000000-0000-0000-0000-00000000" + code);
    }

    public int code() { return code; } // Account number, e.g. 2200.

    public Side normalSide() { return normalSide; } // D for assets, C for liabilities.

    public UUID id() { return id; } // Database id.

    /** Phase 5: finds a system account by its 4-digit code, e.g. "1900". Unknown code = 400 Bad Request. */
    public static SystemAccount byCode(String code) {
        for (SystemAccount a : values()) { // Only six accounts, so a loop is fine.
            // Compare as text, because the request sends text.
            if (String.valueOf(a.code).equals(code)) return a;
        }
        // Better to stop than to post money to a guessed account.
        throw new IllegalArgumentException("unknown system account code: " + code);
    }
}
