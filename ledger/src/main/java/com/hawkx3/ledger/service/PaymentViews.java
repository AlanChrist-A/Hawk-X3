/*
 * PaymentViews.java - reads one payment, with its journals, as the API shows it.
 *
 * Why its own class: every payment service and the idempotency gate need the same read.
 *   One shared reader avoids copies and avoids services depending on each other in a circle.
 * Safe to change: what the view contains, together with PaymentView.java.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.repository.LedgerRepository;
import com.hawkx3.ledger.repository.PaymentRepository;
import org.springframework.stereotype.Component;

import java.util.Optional;
import java.util.UUID;

@Component
public class PaymentViews {

    private final PaymentRepository paymentsDb; // Payment rows.
    private final LedgerRepository ledger; // Journals.

    public PaymentViews(PaymentRepository paymentsDb, LedgerRepository ledger) {
        this.paymentsDb = paymentsDb;
        this.ledger = ledger;
    }

    /** A payment with its journals, or empty. Runs inside the caller's transaction if there is one. */
    public Optional<PaymentView> find(UUID id) {
        return paymentsDb.findPayment(id).map(p -> new PaymentView(
                p.id(), p.type(), p.fromAccount(), p.toAccount(), p.amountPaise(), p.state(), p.failureReason(),
                p.rrn(), p.counterparty(), p.originalPaymentId(),
                ledger.journalsFor(p.id()), p.createdAt().toInstant()));
    }
}
