/*
 * InwardService.java - money arriving from ANOTHER bank into a Hawk account (ARCHITECTURE.md 4.3, 5.1).
 *
 * What this file does, in ONE transaction per delivery from the switch:
 *   1. Lock the receiver's balance row.
 *   2. Seen this RRN before? Return the first answer again (H5: one RRN posts at most once).
 *   3. Decide ACCEPTED or REJECTED (closed account, bad refund link).
 *   4. Save an INWARD payment (POSTED or FAILED) and, if accepted, its journal:
 *        normal inward:    INWARD_CREDIT   DR 1200 Inward Receivable, CR receiver
 *        refund of outward: OUTWARD_REFUND DR 1200 Inward Receivable, CR original sender,
 *                          and the ORIGINAL outward payment moves POSTED -> REFUNDED.
 * Why the switch may deliver the same RRN many times: if we crash before replying, it sends
 *   again. The RRN check makes every repeat a harmless no-op.
 * Who uses it: api/InternalSwitchController (POST /internal/switch/inward).
 * Safe to change: rejection reasons. Keep lock -> RRN check -> write, in that order.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.JournalRecipe;
import com.hawkx3.ledger.core.Money;
import com.hawkx3.ledger.core.PaymentState;
import com.hawkx3.ledger.repository.LedgerRepository;
import com.hawkx3.ledger.repository.PaymentRepository;
import com.hawkx3.ledger.repository.PaymentRepository.LockedAccount;
import com.hawkx3.ledger.repository.PaymentRepository.PaymentRow;
import com.hawkx3.ledger.service.CrashPoints.Point;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.Optional;
import java.util.UUID;

@Service
public class InwardService {

    /** One delivery from the switch. The JSON names match what the switch sends (camelCase). */
    public record InwardRequest(String rrn, UUID toAccount, long amountPaise, String payerVpa, String originalRrn) {}

    /** Our answer. result = ACCEPTED (money credited) or REJECTED (nothing credited). */
    public record InwardResult(String result, String reason, UUID paymentId) {}

    private final PaymentRepository paymentsDb;
    private final LedgerRepository ledger;
    private final CrashPoints crash;

    public InwardService(PaymentRepository paymentsDb, LedgerRepository ledger, CrashPoints crash) {
        this.paymentsDb = paymentsDb;
        this.ledger = ledger;
        this.crash = crash;
    }

    @Transactional // CAREFUL: the payment, its journal and (for a refund) the original's state move commit together.
    public InwardResult receive(InwardRequest r) {
        // ---- 0. Check the message itself (400 for nonsense; the switch would never send it).
        if (r.rrn() == null || r.rrn().isBlank() || r.rrn().length() > 40) throw new IllegalArgumentException("rrn must be 1-40 characters");
        if (r.toAccount() == null) throw new IllegalArgumentException("toAccount is required");
        Money amount = Money.ofPaise(r.amountPaise()); // H3.
        String payer = r.payerVpa() == null || r.payerVpa().isBlank() ? "unknown@otherbank" : r.payerVpa();
        if (payer.length() > 100) throw new IllegalArgumentException("payerVpa must be at most 100 characters");
        // Unknown account: refuse without saving (a payment row needs a real account). Accounts are never
        // deleted, so every repeat of this RRN gets the same answer.
        if (!ledger.isCustomerOrMerchant(r.toAccount())) return new InwardResult("REJECTED", "UNKNOWN_ACCOUNT", null);

        // ---- 1. Lock the receiver. Two deliveries of the same RRN now run one after the other.
        LockedAccount receiver = paymentsDb.lockInIdOrder(r.toAccount(), r.toAccount()).get(r.toAccount());

        // ---- 2. H5: seen this RRN? (Read AFTER the lock, so we see a delivery that just committed.)
        Optional<PaymentRow> seen = paymentsDb.findByRrn(r.rrn());
        if (seen.isPresent()) return answerFor(seen.get()); // Same answer as the first time. Nothing new.

        // ---- 3. Decide.
        String failure = null; // null = accept.
        PaymentRow original = null; // Set when this is a refund of one of our outward payments.
        if (r.originalRrn() != null) {
            original = paymentsDb.findByRrn(r.originalRrn()).orElse(null);
            if (original == null || !"OUTWARD".equals(original.type())) failure = "REFUND_ORIGINAL_NOT_FOUND";
            else if (original.state() == PaymentState.PENDING) {
                // We have not finished the original yet (recovery will). Ask the switch to retry later
                // instead of rejecting a refund that is genuinely owed.
                throw new LedgerErrors.TryLater("original payment " + r.originalRrn() + " is still PENDING");
            } else if (original.state() != PaymentState.POSTED) failure = "REFUND_ORIGINAL_NOT_POSTED";
            else if (!original.fromAccount().equals(r.toAccount()) || original.amountPaise() != amount.paise()) {
                failure = "REFUND_MISMATCH"; // A refund must return the full amount to the original sender.
            }
        }
        if (failure == null && "CLOSED".equals(receiver.status())) failure = "RECEIVER_CLOSED"; // DEBIT_BLOCKED may still receive.
        PaymentState state = failure == null ? PaymentState.POSTED : PaymentState.FAILED;

        // ---- 4. Save.
        UUID paymentId = UUID.randomUUID();
        paymentsDb.insertPayment(paymentId, "INWARD", null, r.toAccount(), amount, state, failure,
                r.rrn(), payer, original == null ? null : original.id(), null);
        paymentsDb.insertTransition(paymentId, null, state, failure == null ? "inward credited" : failure);
        if (state == PaymentState.POSTED && original == null) {
            ledger.postJournal(paymentId, JournalRecipe.inwardCredit(r.toAccount(), amount)); // DR 1200, CR receiver.
        } else if (state == PaymentState.POSTED) {
            ledger.postJournal(paymentId, JournalRecipe.outwardRefund(r.toAccount(), amount)); // DR 1200, CR original sender.
            // CAREFUL: the original can be refunded only once. moveState is conditional, so a second
            // refund that slipped through would fail here and roll back this whole delivery.
            if (!paymentsDb.moveState(original.id(), PaymentState.POSTED, PaymentState.REFUNDED, null)) {
                throw new IllegalStateException("original payment " + original.id() + " was refunded concurrently");
            }
            paymentsDb.insertTransition(original.id(), PaymentState.POSTED, PaymentState.REFUNDED, "refunded by inward " + r.rrn());
        }
        crash.reached(Point.INWARD_IN_TX); // Test hook: everything above rolls back.
        return new InwardResult(failure == null ? "ACCEPTED" : "REJECTED", failure, paymentId);
    }

    /** The answer for an RRN we already have. */
    private static InwardResult answerFor(PaymentRow p) {
        boolean ok = p.state() == PaymentState.POSTED || p.state() == PaymentState.REFUNDED; // Credited.
        return new InwardResult(ok ? "ACCEPTED" : "REJECTED", p.failureReason(), p.id());
    }
}
