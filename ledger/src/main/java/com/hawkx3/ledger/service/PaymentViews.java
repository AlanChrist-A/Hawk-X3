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

// @Component = Spring makes one object of this class at startup and gives it to whoever needs it.
@Component
public class PaymentViews {

    private final PaymentRepository paymentsDb; // Payment rows.
    private final LedgerRepository ledger; // Journals.

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public PaymentViews(PaymentRepository paymentsDb, LedgerRepository ledger) {
        // Keep them in fields, so the method below can use them.
        this.paymentsDb = paymentsDb;
        this.ledger = ledger;
    }

    /** A payment with its journals, or empty. Runs inside the caller's transaction if there is one. */
    public Optional<PaymentView> find(UUID id) {
        // map(...) runs only when the payment was found.
        return paymentsDb.findPayment(id).map(p -> new PaymentView(
                // Copy the payment's own fields.
                p.id(), p.type(), p.fromAccount(), p.toAccount(), p.amountPaise(), p.state(), p.failureReason(),
                // Fields used only by payments through the network; empty for on-us.
                p.rrn(), p.counterparty(), p.originalPaymentId(),
                // Add its journals, so the caller can see how the money moved.
                ledger.journalsFor(p.id()), p.createdAt().toInstant()));
    }
}
