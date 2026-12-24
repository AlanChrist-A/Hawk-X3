/*
 * AccountView.java - one account as the API shows it. See LedgerViews.java for the family of records.
 */
package com.hawkx3.ledger.service;

import java.util.UUID;

// What the API shows of an account.
public record AccountView(
        UUID id, // Account ID.
        String name, // Fake display name (simulated data only).
        String kind, // CUSTOMER or MERCHANT.
        String status, // ACTIVE, DEBIT_BLOCKED or CLOSED.
        long balancePaise, // Current balance in whole paise.
        long lastSeq) {} // Sequence number of the latest entry (0 = no entries yet).
