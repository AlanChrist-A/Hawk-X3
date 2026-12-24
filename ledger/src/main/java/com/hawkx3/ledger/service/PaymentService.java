/*
 * PaymentService.java - safe on-us payments and on-us refunds (ARCHITECTURE.md 5.2, 5.6, 5.7).
 *
 * What this file does, for one on-us payment, all inside ONE database transaction:
 *   1. Check the request (type, amount, accounts).
 *   2. Claim the Idempotency-Key, or return a replay if it was already used (IdempotencyGate).
 *   3. Lock both accounts in id order (no deadlocks).
 *   4. Check sender status and funds; decide POSTED or FAILED.
 *   5. Save the payment, its history row and (if POSTED) one balanced ON_US journal.
 *   6. Link the key to the payment, then COMMIT.
 * And refund(): returns a POSTED on-us payment with a NEW journal (history is never edited).
 * Why one transaction: on-us needs no network call, so everything commits together or
 *   not at all. A crash anywhere means nothing was saved and the caller can safely retry.
 * Who uses it: api/PaymentController, tests, and (later) the bank simulator.
 *   Outward payments live in OutwardPaymentService, because they call the switch.
 * Safe to change: failure reasons and validation. Keep the step order: key -> lock -> check -> write.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.JournalRecipe;
import com.hawkx3.ledger.core.Money;
import com.hawkx3.ledger.core.PaymentState;
import com.hawkx3.ledger.repository.LedgerRepository;
import com.hawkx3.ledger.repository.PaymentRepository;
import com.hawkx3.ledger.repository.PaymentRepository.LockedAccount;
import com.hawkx3.ledger.repository.PaymentRepository.PaymentRow;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest; // Computes SHA-256 hashes.
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat; // Turns bytes into hex text.
import java.util.Map;
import java.util.Optional;
import java.util.UUID;

// @Service = business rules live here. Spring makes one object at startup and shares it.
@Service
// Payments where both people have an account in our bank.
public class PaymentService {

    private final PaymentRepository paymentsDb; // Payments, keys, locks.
    private final LedgerRepository ledger; // Journals and accounts.
    private final IdempotencyGate keys; // Idempotency-Key rules.
    private final PaymentViews views; // Reads a payment as the API shows it.

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public PaymentService(PaymentRepository paymentsDb, LedgerRepository ledger, IdempotencyGate keys, PaymentViews views) {
        // Keep them in fields, so the methods below can use them.
        this.paymentsDb = paymentsDb;
        this.ledger = ledger;
        this.keys = keys;
        this.views = views;
    }

    /**
     * Makes an on-us payment, or returns a replay if this key was already used.
     * @throws IllegalArgumentException bad input (HTTP 400), e.g. zero amount or paying yourself
     * @throws LedgerErrors.UnsupportedType not ON_US (422)
     * @throws LedgerErrors.UnknownAccount unknown or system account (422)
     * @throws LedgerErrors.KeyReused same key, different request (422)
     * @throws LedgerErrors.KeyInProgress the first request with this key is still running (409)
     */
    @Transactional // CAREFUL: everything below commits together or not at all.
    // The key says WHICH attempt this is; req says WHAT to do.
    public PaymentOutcome payOnUs(String idempotencyKey, PaymentRequest req) {
        // ---- 1. Check the request before touching any data. Client errors are not saved against the key.
        IdempotencyGate.checkKey(idempotencyKey);
        if (!"ON_US".equals(req.type())) { // OUTWARD goes to OutwardPaymentService.
            // Becomes HTTP 422.
            throw new LedgerErrors.UnsupportedType(req.type());
        }
        Money amount = Money.ofPaise(req.amountPaise()); // H3: throws IllegalArgumentException for <= 0.
        // Both accounts are needed.
        if (req.fromAccount() == null || req.toAccount() == null) {
            // Becomes HTTP 400.
            throw new IllegalArgumentException("fromAccount and toAccount are required");
        }
        if (req.payeeVpa() != null) { // An on-us payment has no outside payee.
            // Becomes HTTP 400.
            throw new IllegalArgumentException("payeeVpa is only for OUTWARD payments");
        }
        // Paying yourself would lock the same row twice and move nothing.
        if (req.fromAccount().equals(req.toAccount())) {
            // Becomes HTTP 400.
            throw new IllegalArgumentException("fromAccount and toAccount must differ");
        }
        // Accounts are never deleted (no DELETE right), so checking existence before locking is safe.
        for (UUID id : new UUID[] {req.fromAccount(), req.toAccount()}) {
            // This also refuses the bank's own accounts, so nobody can pay from the bank's cash.
            if (!ledger.isCustomerOrMerchant(id)) throw new LedgerErrors.UnknownAccount(id);
        }

        // ---- 2. Idempotency: exactly one request per key does the work (H4).
        Optional<PaymentOutcome> replay = keys.claimOrReplay(idempotencyKey, requestHash(req));
        if (replay.isPresent()) return replay.get(); // Already done: nothing new happens.

        // ---- 3. Lock both balance rows in id order (deadlock-free), until COMMIT.
        Map<UUID, LockedAccount> locked = paymentsDb.lockInIdOrder(req.fromAccount(), req.toAccount());
        // The locked row of the person who pays.
        LockedAccount sender = locked.get(req.fromAccount());
        // The locked row of the person who receives.
        LockedAccount receiver = locked.get(req.toAccount());

        // ---- 4. Decide. These checks read the LOCKED rows, so no other payment can change them meanwhile.
        String failure = null; // null = OK to post.
        // The risk worker may have blocked this account a moment ago.
        if (!"ACTIVE".equals(sender.status())) {
            failure = "SENDER_NOT_ACTIVE"; // DEBIT_BLOCKED or CLOSED accounts cannot send.
        // The sender is fine. Can the receiver take money?
        } else if ("CLOSED".equals(receiver.status())) {
            failure = "RECEIVER_CLOSED"; // A closed account cannot receive. (DEBIT_BLOCKED can still receive.)
        // Is there enough money? The row is locked, so this number cannot change before we commit.
        } else if (sender.balancePaise() < amount.paise()) {
            failure = "INSUFFICIENT_FUNDS"; // H6 would refuse it anyway; this gives a clean FAILED payment instead of an error.
        }
        // No failure reason means the payment is good.
        PaymentState state = failure == null ? PaymentState.POSTED : PaymentState.FAILED;

        // ---- 5. Write the payment, its first history row and (if POSTED) the journal.
        UUID paymentId = UUID.randomUUID();
        // A failed payment is saved too: the customer and support can see what happened.
        paymentsDb.insertPayment(paymentId, "ON_US", req.fromAccount(), req.toAccount(), amount, state, failure);
        // The first line of its history.
        paymentsDb.insertTransition(paymentId, null, state, failure == null ? "on-us payment posted" : failure);
        // Money moves only for a POSTED payment.
        if (state == PaymentState.POSTED) {
            ledger.postJournal(paymentId, JournalRecipe.onUs(req.fromAccount(), req.toAccount(), amount)); // One whole, balanced journal.
        }

        // ---- 6. Link the key to this payment and save the first answer.
        // Read it back in the shape the API shows.
        PaymentView view = views.find(paymentId).orElseThrow();
        // From now on, a retry with this key returns this payment.
        keys.complete(idempotencyKey, view, PaymentOutcome.httpStatus(state));
        // false = this is new, not a repeat.
        return new PaymentOutcome(view, false);
    }

    /**
     * Refunds a POSTED on-us payment in full: the receiver pays the sender back with a NEW
     * ON_US_REFUND journal, and the payment moves POSTED -> REFUNDED.
     * Safe to repeat: a second call finds REFUNDED and returns the payment unchanged
     * (and the database allows only one ON_US_REFUND journal per payment anyway).
     * @throws LedgerErrors.UnknownPayment no such payment (404)
     * @throws LedgerErrors.RefundNotAllowed not on-us, not POSTED, or the receiver cannot pay it back (422)
     */
    @Transactional // CAREFUL: state move and refund journal commit together, or not at all.
    // Refunds the whole amount.
    public PaymentView refund(UUID paymentId) {
        // No such payment: HTTP 404.
        PaymentRow p = paymentsDb.findPayment(paymentId).orElseThrow(() -> new LedgerErrors.UnknownPayment(paymentId));
        if (!"ON_US".equals(p.type())) { // Outward refunds come FROM the other bank, as a new inward payment.
            // Becomes HTTP 422, with a message that explains what to do instead.
            throw new LedgerErrors.RefundNotAllowed("only ON_US payments can be refunded here; an outward payment is "
                    + "refunded by the other bank and arrives as a new inward payment");
        }
        // Lock both accounts in id order (same rule as payments, so refunds and payments cannot deadlock).
        Map<UUID, LockedAccount> locked = paymentsDb.lockInIdOrder(p.fromAccount(), p.toAccount());
        // Read the state again AFTER the lock: a refund running at the same time has now finished.
        PaymentRow now = paymentsDb.findPayment(paymentId).orElseThrow();
        if (now.state() == PaymentState.REFUNDED) return views.find(paymentId).orElseThrow(); // Already done.
        // FAILED or PENDING: there is no money to give back.
        if (now.state() != PaymentState.POSTED) {
            // Name the current state in the message.
            throw new LedgerErrors.RefundNotAllowed("payment is " + now.state() + ", only POSTED can be refunded");
        }
        LockedAccount payer = locked.get(p.toAccount()); // The original RECEIVER pays the refund.
        LockedAccount payee = locked.get(p.fromAccount()); // The original SENDER gets it back.
        // A blocked receiver cannot send money, not even as a refund.
        if (!"ACTIVE".equals(payer.status())) throw new LedgerErrors.RefundNotAllowed("receiver account is " + payer.status());
        // A closed account cannot receive it.
        if ("CLOSED".equals(payee.status())) throw new LedgerErrors.RefundNotAllowed("sender account is CLOSED");
        // The receiver may have spent the money already.
        if (payer.balancePaise() < p.amountPaise()) throw new LedgerErrors.RefundNotAllowed("receiver has insufficient funds");

        paymentsDb.moveState(paymentId, PaymentState.POSTED, PaymentState.REFUNDED, null); // H8 trigger checks the move.
        // Add a history line.
        paymentsDb.insertTransition(paymentId, PaymentState.POSTED, PaymentState.REFUNDED, "on-us refund");
        // A NEW journal in the opposite direction. The old one stays untouched.
        ledger.postJournal(paymentId, JournalRecipe.onUsRefund(p.toAccount(), p.fromAccount(), Money.ofPaise(p.amountPaise())));
        // Return the payment as it is now: REFUNDED.
        return views.find(paymentId).orElseThrow();
    }

    /** A payment with its journals, or empty. */
    @Transactional(readOnly = true)
    public Optional<PaymentView> find(UUID id) {
        // Reads only.
        return views.find(id);
    }

    /**
     * SHA-256 fingerprint of the request. Two requests with the same key but a different
     * fingerprint mean the caller reused a key for a different payment.
     * The payee is added only when present, so on-us fingerprints are the same as in Phase 2.
     */
    static String requestHash(PaymentRequest req) {
        String canonical = req.type() + "|" + req.fromAccount() + "|" + req.toAccount() + "|" + req.amountPaise() // Fixed field order.
                // A null payee adds nothing, so old fingerprints stay valid.
                + (req.payeeVpa() == null ? "" : "|" + req.payeeVpa());
        // SHA-256 turns text of any length into 64 hex characters. One changed letter gives a completely different result.
        try {
            // UTF_8 is named on purpose, so every computer gets the same bytes.
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(canonical.getBytes(StandardCharsets.UTF_8));
            // Bytes to readable hex text.
            return HexFormat.of().formatHex(digest);
        } catch (NoSuchAlgorithmException e) { // Every Java runtime must include SHA-256, so this cannot happen.
            // Needed only because Java makes us handle this error.
            throw new IllegalStateException(e);
        }
    }
}
