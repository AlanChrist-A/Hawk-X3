/*
 * OutwardPaymentService.java - a Hawk customer pays someone at ANOTHER bank (ARCHITECTURE.md 5.3).
 *
 * What this file does, in three steps:
 *   TX1   (one transaction) claim the key, lock the sender, check funds, save a PENDING payment
 *         with a fresh RRN, and debit the sender into 2200 Outward Clearing. COMMIT.
 *   CALL  send the payment to the switch (NO transaction open while we wait).
 *   TX2   switch said SUCCESS -> POSTED; FAILED/VOIDED -> REVERSED (money back).
 *         No answer (timeout) -> leave it PENDING. Recovery finds out later.
 * The two most important rules (CAREFUL):
 *   1. Debit FIRST, then call the switch. If we crash after the call, the saved PENDING
 *      payment tells recovery to go and check. Calling first could move money we never recorded.
 *   2. Never hold a database transaction during the network call. One slow switch would
 *      otherwise hold row locks and freeze every payment from that customer.
 * Reply: 201 POSTED, 200 REVERSED, or 202 PENDING (ask again later; a retry shows the live state).
 * Who uses it: api/PaymentController.
 * Safe to change: validation and reasons. Keep the step order and the crash points.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.JournalRecipe;
import com.hawkx3.ledger.core.Money;
import com.hawkx3.ledger.core.PaymentState;
import com.hawkx3.ledger.repository.LedgerRepository;
import com.hawkx3.ledger.repository.PaymentRepository;
import com.hawkx3.ledger.repository.PaymentRepository.LockedAccount;
import com.hawkx3.ledger.service.CrashPoints.Point;
import com.hawkx3.ledger.switchclient.SwitchClient;
import com.hawkx3.ledger.switchclient.SwitchClient.PayAnswer;
import com.hawkx3.ledger.switchclient.SwitchClient.SwitchUnavailable;
import org.slf4j.Logger; // Logging API used by Spring Boot.
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.security.SecureRandom; // Unpredictable random numbers for RRNs.
import java.time.Duration;
import java.util.HexFormat;
import java.util.Optional;
import java.util.UUID;

@Service
public class OutwardPaymentService {

    private static final Logger log = LoggerFactory.getLogger(OutwardPaymentService.class);
    private static final SecureRandom RANDOM = new SecureRandom(); // Thread-safe.

    /** What TX1 decided: either a finished answer (replay or FAILED), or a PENDING payment to send. */
    private record Tx1(PaymentOutcome done, UUID paymentId, String rrn) {}

    private final PaymentRepository paymentsDb;
    private final LedgerRepository ledger;
    private final IdempotencyGate keys;
    private final PaymentViews views;
    private final PaymentResolver resolver;
    private final SwitchClient switchClient;
    private final CrashPoints crash;
    private final TransactionTemplate tx;
    private final Duration firstCheckAfter; // When recovery may first look at a PENDING payment.

    public OutwardPaymentService(PaymentRepository paymentsDb, LedgerRepository ledger, IdempotencyGate keys,
                                 PaymentViews views, PaymentResolver resolver, SwitchClient switchClient,
                                 CrashPoints crash, PlatformTransactionManager txManager,
                                 // CHANGE ME: must be longer than the switch read timeout, so recovery does not
                                 // ask about a payment whose live call is still waiting for an answer.
                                 @Value("${hawk.recovery.first-check-after:10s}") Duration firstCheckAfter) {
        this.paymentsDb = paymentsDb;
        this.ledger = ledger;
        this.keys = keys;
        this.views = views;
        this.resolver = resolver;
        this.switchClient = switchClient;
        this.crash = crash;
        this.tx = new TransactionTemplate(txManager);
        this.firstCheckAfter = firstCheckAfter;
    }

    /**
     * Sends money to another bank, or returns a replay if this key was already used.
     * Same errors as PaymentService.payOnUs (400, 409, 422).
     */
    public PaymentOutcome pay(String idempotencyKey, PaymentRequest req) {
        // ---- 0. Check the request. Client errors are never saved against the key.
        IdempotencyGate.checkKey(idempotencyKey);
        Money amount = Money.ofPaise(req.amountPaise()); // H3: refuses <= 0 with a 400.
        if (req.fromAccount() == null) throw new IllegalArgumentException("fromAccount is required");
        if (req.toAccount() != null) throw new IllegalArgumentException("toAccount must be empty for OUTWARD; use payeeVpa");
        if (req.payeeVpa() == null || req.payeeVpa().isBlank() || req.payeeVpa().length() > 100) {
            throw new IllegalArgumentException("payeeVpa (the receiver at the other bank) must be 1-100 characters");
        }
        if (!ledger.isCustomerOrMerchant(req.fromAccount())) throw new LedgerErrors.UnknownAccount(req.fromAccount());

        // ---- TX1: key, lock, check, PENDING payment + debit. All or nothing.
        Tx1 first = tx.execute(status -> {
            Optional<PaymentOutcome> replay = keys.claimOrReplay(idempotencyKey, PaymentService.requestHash(req));
            if (replay.isPresent()) return new Tx1(replay.get(), null, null); // Already handled: show the live state.

            // Lock the sender's balance row (same function as on-us; one account = the same id twice).
            LockedAccount sender = paymentsDb.lockInIdOrder(req.fromAccount(), req.fromAccount()).get(req.fromAccount());
            String failure = null; // null = OK to send.
            if (!"ACTIVE".equals(sender.status())) failure = "SENDER_NOT_ACTIVE"; // Blocked or closed.
            else if (sender.balancePaise() < amount.paise()) failure = "INSUFFICIENT_FUNDS"; // H6.

            UUID paymentId = UUID.randomUUID();
            String rrn = newRrn(); // Our reference for the network. The switch never pays one RRN twice.
            if (failure != null) { // Refused before any money moved: FAILED, and the switch is never called.
                paymentsDb.insertPayment(paymentId, "OUTWARD", req.fromAccount(), null, amount, PaymentState.FAILED,
                        failure, rrn, req.payeeVpa(), null, null);
                paymentsDb.insertTransition(paymentId, null, PaymentState.FAILED, failure);
                PaymentView view = views.find(paymentId).orElseThrow();
                keys.complete(idempotencyKey, view, PaymentOutcome.httpStatus(PaymentState.FAILED));
                return new Tx1(new PaymentOutcome(view, false), null, null);
            }
            // CAREFUL: rule 1 - the debit is saved BEFORE we ask the network to move the money.
            paymentsDb.insertPayment(paymentId, "OUTWARD", req.fromAccount(), null, amount, PaymentState.PENDING,
                    null, rrn, req.payeeVpa(), null, firstCheckAfter);
            paymentsDb.insertTransition(paymentId, null, PaymentState.PENDING, "debited, sending to switch");
            ledger.postJournal(paymentId, JournalRecipe.outwardDebit(req.fromAccount(), amount)); // DR sender, CR 2200.
            crash.reached(Point.OUTWARD_IN_TX1); // Test hook: a crash here rolls back everything, key included.
            keys.complete(idempotencyKey, views.find(paymentId).orElseThrow(), 202); // Retries now see this payment.
            return new Tx1(null, paymentId, rrn);
        });
        if (first.done() != null) return first.done(); // Replay or FAILED: nothing to send.

        // ---- CALL the switch. No transaction is open here (rule 2).
        crash.reached(Point.OUTWARD_AFTER_TX1); // Test hook: PENDING saved, switch never called.
        PayAnswer answer;
        try {
            answer = switchClient.pay(first.rrn(), req.fromAccount(), req.payeeVpa(), amount.paise());
        } catch (SwitchUnavailable e) { // Timeout or error: the result is UNKNOWN. Keep it PENDING.
            log.warn("outward {} rrn {} stays PENDING: {}", first.paymentId(), first.rrn(), e.getMessage());
            return new PaymentOutcome(views.find(first.paymentId()).orElseThrow(), false); // 202.
        }
        crash.reached(Point.OUTWARD_AFTER_SWITCH); // Test hook: the switch decided, we did not record it.

        // ---- TX2: record the network's answer.
        switch (answer.status()) {
            case SUCCESS -> resolver.post(first.paymentId(), "switch: SUCCESS");
            case FAILED -> resolver.reverse(first.paymentId(), answer.reason() == null ? "SWITCH_FAILED" : answer.reason());
            case VOIDED -> resolver.reverse(first.paymentId(), "VOIDED"); // Only if recovery already voided it.
            default -> log.warn("outward {} unexpected switch answer {}", first.paymentId(), answer.status()); // Stays PENDING.
        }
        crash.reached(Point.OUTWARD_AFTER_TX2); // Test hook: all saved, reply lost. A retry returns the result.
        return new PaymentOutcome(views.find(first.paymentId()).orElseThrow(), false);
    }

    /**
     * A new network reference: "HX" + 16 random hex characters.
     * Real UPI RRNs are 12 digits; we use more randomness so a collision is practically impossible.
     * If one ever happened, the UNIQUE index on payments.rrn (H5) would refuse it, never double-pay.
     */
    static String newRrn() {
        byte[] bytes = new byte[8]; // 8 bytes = 16 hex characters.
        RANDOM.nextBytes(bytes);
        return "HX" + HexFormat.of().withUpperCase().formatHex(bytes);
    }
}
