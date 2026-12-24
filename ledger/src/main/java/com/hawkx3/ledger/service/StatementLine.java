/*
 * StatementLine.java - one line of an account statement, in sequence order.
 */
package com.hawkx3.ledger.service;

import java.time.Instant; // A moment in time (UTC).
import java.util.UUID;

// One line of an account statement.
public record StatementLine(
        long seq, // 1, 2, 3 ... per account, with no gaps (H7/H10).
        UUID journalId, // The journal this line belongs to.
        String journalKind, // e.g. OPENING_DEPOSIT, ON_US.
        UUID paymentId, // The payment, or null for an opening deposit.
        String side, // "D" (money out of a customer account) or "C" (money in).
        long amountPaise, // Always above zero; the side gives the direction.
        long balanceAfter, // Balance right after this line.
        Instant postedAt) {} // When it was written.
