/*
 * PaymentView.java - a payment as the API shows it, including its journals.
 *
 * The first answer for an Idempotency-Key is also saved as JSON in idempotency_keys.response_body
 * (an audit copy). Since Phase 3 a RETRY gets the payment's CURRENT state instead, so a payment
 * that was PENDING on the first answer shows its final result on a later retry.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.PaymentState;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

// What the outside world sees of a payment. Separate from the database row, so the table can change without breaking callers.
public record PaymentView(
        UUID id, // Payment ID.
        String type, // ON_US, OUTWARD or INWARD.
        UUID fromAccount, // Sender at Hawk (null for INWARD).
        UUID toAccount, // Receiver at Hawk (null for OUTWARD).
        long amountPaise, // Whole paise.
        PaymentState state, // PENDING, POSTED, FAILED, REVERSED or REFUNDED.
        String failureReason, // Why it failed or was reversed, or null.
        String rrn, // Network reference (OUTWARD/INWARD), null for ON_US.
        String counterparty, // The outside VPA (OUTWARD/INWARD), null for ON_US.
        UUID originalPaymentId, // For a refund that arrived as an inward payment: the payment it refunds.
        List<JournalRef> journals, // Journals written for it, oldest first (empty if FAILED).
        Instant createdAt) {} // When it was created.
