/*
 * PaymentResolver.java - finishes a PENDING outward payment: POSTED or REVERSED.
 *
 * What this file does: two small transactions ("TX2" in ARCHITECTURE.md 5.3):
 *   post(id)     PENDING -> POSTED. No journal: the sender was already debited in TX1.
 *   reverse(id)  PENDING -> REVERSED, plus a NEW OUTWARD_REVERSAL journal that gives the money back.
 * Why it exists: the live request (OutwardPaymentService) and recovery (RecoveryWorker) must
 *   finish payments in EXACTLY the same way. One shared class means one set of rules.
 * CAREFUL: both can try to finish the same payment at the same moment. moveState only
 *   succeeds for the first; the second gets false and writes nothing. On top of that the
 *   database allows only one OUTWARD_REVERSAL journal per payment (UNIQUE payment_id, kind).
 * Who uses it: OutwardPaymentService and RecoveryWorker.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.JournalRecipe;
import com.hawkx3.ledger.core.Money;
import com.hawkx3.ledger.core.PaymentState;
import com.hawkx3.ledger.repository.LedgerRepository;
import com.hawkx3.ledger.repository.PaymentRepository;
import com.hawkx3.ledger.repository.PaymentRepository.PaymentRow;
import com.hawkx3.ledger.service.CrashPoints.Point;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate; // Runs a block of code inside one transaction.

import java.util.UUID;

@Component
public class PaymentResolver {

    private final PaymentRepository paymentsDb;
    private final LedgerRepository ledger;
    private final CrashPoints crash;
    private final TransactionTemplate tx; // BEGIN ... COMMIT around each method below.

    public PaymentResolver(PaymentRepository paymentsDb, LedgerRepository ledger, CrashPoints crash,
                           PlatformTransactionManager txManager) {
        this.paymentsDb = paymentsDb;
        this.ledger = ledger;
        this.crash = crash;
        this.tx = new TransactionTemplate(txManager);
    }

    /** PENDING -> POSTED. Returns true if this call made the move (false = someone else already finished it). */
    public boolean post(UUID paymentId, String why) {
        return Boolean.TRUE.equals(tx.execute(status -> {
            if (!paymentsDb.moveState(paymentId, PaymentState.PENDING, PaymentState.POSTED, null)) return false; // Lost the race.
            paymentsDb.insertTransition(paymentId, PaymentState.PENDING, PaymentState.POSTED, why);
            crash.reached(Point.RESOLVE_IN_TX); // Test hook: a crash here rolls the whole move back.
            return true;
        }));
    }

    /**
     * PENDING -> REVERSED, and the sender gets the money back with a mirror journal.
     * @param reason why (saved on the payment), e.g. BENEFICIARY_BANK_DECLINED or VOIDED.
     */
    public boolean reverse(UUID paymentId, String reason) {
        return Boolean.TRUE.equals(tx.execute(status -> {
            PaymentRow p = paymentsDb.findPayment(paymentId).orElseThrow();
            if (!paymentsDb.moveState(paymentId, PaymentState.PENDING, PaymentState.REVERSED, reason)) return false; // Lost the race.
            paymentsDb.insertTransition(paymentId, PaymentState.PENDING, PaymentState.REVERSED, reason);
            // CAREFUL: a NEW journal that cancels the debit. History is never edited (H2).
            ledger.postJournal(paymentId, JournalRecipe.outwardReversal(p.fromAccount(), Money.ofPaise(p.amountPaise())));
            crash.reached(Point.RESOLVE_IN_TX); // Test hook: a crash here rolls the state move AND the journal back.
            return true;
        }));
    }
}
