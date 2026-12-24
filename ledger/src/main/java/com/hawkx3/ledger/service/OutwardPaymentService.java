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

// @Service = business rules live here. Spring makes one object at startup and shares it.
@Service
// The hardest part of the bank: our database and the network cannot commit together, so every gap needs a plan.
public class OutwardPaymentService {

    // The log writer of this class.
    private static final Logger log = LoggerFactory.getLogger(OutwardPaymentService.class);
    private static final SecureRandom RANDOM = new SecureRandom(); // Thread-safe.

    /** What TX1 decided: either a finished answer (replay or FAILED), or a PENDING payment to send. */
    private record Tx1(PaymentOutcome done, UUID paymentId, String rrn) {}

    // Reads and writes payments, their history and the idempotency keys.
    private final PaymentRepository paymentsDb;
    // Writes journals and reads accounts and balances.
    private final LedgerRepository ledger;
    // Makes sure one Idempotency-Key does its work only once.
    private final IdempotencyGate keys;
    // Reads a payment in the shape the API shows.
    private final PaymentViews views;
    // Finishes a PENDING payment: POSTED or REVERSED.
    private final PaymentResolver resolver;
    // Talks to the UPI switch over HTTP.
    private final SwitchClient switchClient;
    // Test hook: lets a test crash us at an exact step. Off in normal use.
    private final CrashPoints crash;
    // Runs a block of code inside one database transaction that WE start and end.
    private final TransactionTemplate tx;
    private final Duration firstCheckAfter; // When recovery may first look at a PENDING payment.

    // Spring passes these helpers in at startup (dependency injection).
    public OutwardPaymentService(PaymentRepository paymentsDb, LedgerRepository ledger, IdempotencyGate keys,
                                 PaymentViews views, PaymentResolver resolver, SwitchClient switchClient,
                                 CrashPoints crash, PlatformTransactionManager txManager,
                                 // CHANGE ME: must be longer than the switch read timeout, so recovery does not
                                 // ask about a payment whose live call is still waiting for an answer.
                                 @Value("${hawk.recovery.first-check-after:10s}") Duration firstCheckAfter) {
        // Keep them in fields, so pay() can use them.
        this.paymentsDb = paymentsDb;
        this.ledger = ledger;
        this.keys = keys;
        this.views = views;
        this.resolver = resolver;
        this.switchClient = switchClient;
        this.crash = crash;
        // We need two short transactions with a network call between them, so we open them by hand instead of using @Transactional.
        this.tx = new TransactionTemplate(txManager);
        // 10 seconds by default.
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
        // Who pays? This must be known.
        if (req.fromAccount() == null) throw new IllegalArgumentException("fromAccount is required");
        // The receiver is at another bank, so an account of ours here is a mistake by the caller.
        if (req.toAccount() != null) throw new IllegalArgumentException("toAccount must be empty for OUTWARD; use payeeVpa");
        // The UPI address of the receiver is required.
        if (req.payeeVpa() == null || req.payeeVpa().isBlank() || req.payeeVpa().length() > 100) {
            // Becomes HTTP 400.
            throw new IllegalArgumentException("payeeVpa (the receiver at the other bank) must be 1-100 characters");
        }
        // The sender must be a real customer of ours.
        if (!ledger.isCustomerOrMerchant(req.fromAccount())) throw new LedgerErrors.UnknownAccount(req.fromAccount());

        // ---- TX1: key, lock, check, PENDING payment + debit. All or nothing.
        Tx1 first = tx.execute(status -> {
            // New key: go on. Known key: return the payment it already made.
            Optional<PaymentOutcome> replay = keys.claimOrReplay(idempotencyKey, PaymentService.requestHash(req));
            if (replay.isPresent()) return new Tx1(replay.get(), null, null); // Already handled: show the live state.

            // Lock the sender's balance row (same function as on-us; one account = the same id twice).
            LockedAccount sender = paymentsDb.lockInIdOrder(req.fromAccount(), req.fromAccount()).get(req.fromAccount());
            String failure = null; // null = OK to send.
            if (!"ACTIVE".equals(sender.status())) failure = "SENDER_NOT_ACTIVE"; // Blocked or closed.
            else if (sender.balancePaise() < amount.paise()) failure = "INSUFFICIENT_FUNDS"; // H6.

            // Our own id for the payment.
            UUID paymentId = UUID.randomUUID();
            String rrn = newRrn(); // Our reference for the network. The switch never pays one RRN twice.
            if (failure != null) { // Refused before any money moved: FAILED, and the switch is never called.
                // Save the refusal too, so a retry with the same key gets the same answer.
                paymentsDb.insertPayment(paymentId, "OUTWARD", req.fromAccount(), null, amount, PaymentState.FAILED,
                        failure, rrn, req.payeeVpa(), null, null);
                // The first line of its history says why it failed.
                paymentsDb.insertTransition(paymentId, null, PaymentState.FAILED, failure);
                // Read it back in the shape the API shows.
                PaymentView view = views.find(paymentId).orElseThrow();
                // Link the key to this payment.
                keys.complete(idempotencyKey, view, PaymentOutcome.httpStatus(PaymentState.FAILED));
                // Finished: the switch will not be called.
                return new Tx1(new PaymentOutcome(view, false), null, null);
            }
            // CAREFUL: rule 1 - the debit is saved BEFORE we ask the network to move the money.
            paymentsDb.insertPayment(paymentId, "OUTWARD", req.fromAccount(), null, amount, PaymentState.PENDING,
                    null, rrn, req.payeeVpa(), null, firstCheckAfter);
            // History: created as PENDING.
            paymentsDb.insertTransition(paymentId, null, PaymentState.PENDING, "debited, sending to switch");
            ledger.postJournal(paymentId, JournalRecipe.outwardDebit(req.fromAccount(), amount)); // DR sender, CR 2200.
            crash.reached(Point.OUTWARD_IN_TX1); // Test hook: a crash here rolls back everything, key included.
            keys.complete(idempotencyKey, views.find(paymentId).orElseThrow(), 202); // Retries now see this payment.
            // Not finished yet: carry the id and the RRN to the network call below.
            return new Tx1(null, paymentId, rrn);
        });
        if (first.done() != null) return first.done(); // Replay or FAILED: nothing to send.

        // ---- CALL the switch. No transaction is open here (rule 2).
        crash.reached(Point.OUTWARD_AFTER_TX1); // Test hook: PENDING saved, switch never called.
        // What the switch says.
        PayAnswer answer;
        try {
            // CAREFUL: this can take seconds or never answer. That is why no lock or transaction is held here.
            answer = switchClient.pay(first.rrn(), req.fromAccount(), req.payeeVpa(), amount.paise());
        } catch (SwitchUnavailable e) { // Timeout or error: the result is UNKNOWN. Keep it PENDING.
            // Not an error for the customer: the recovery worker will find out the truth.
            log.warn("outward {} rrn {} stays PENDING: {}", first.paymentId(), first.rrn(), e.getMessage());
            return new PaymentOutcome(views.find(first.paymentId()).orElseThrow(), false); // 202.
        }
        crash.reached(Point.OUTWARD_AFTER_SWITCH); // Test hook: the switch decided, we did not record it.

        // ---- TX2: record the network's answer.
        switch (answer.status()) {
            // The network paid: PENDING becomes POSTED.
            case SUCCESS -> resolver.post(first.paymentId(), "switch: SUCCESS");
            // The network refused: the customer gets the money back.
            case FAILED -> resolver.reverse(first.paymentId(), answer.reason() == null ? "SWITCH_FAILED" : answer.reason());
            case VOIDED -> resolver.reverse(first.paymentId(), "VOIDED"); // Only if recovery already voided it.
            default -> log.warn("outward {} unexpected switch answer {}", first.paymentId(), answer.status()); // Stays PENDING.
        }
        crash.reached(Point.OUTWARD_AFTER_TX2); // Test hook: all saved, reply lost. A retry returns the result.
        // Read it again, because the state has just changed.
        return new PaymentOutcome(views.find(first.paymentId()).orElseThrow(), false);
    }

    /**
     * A new network reference: "HX" + 16 random hex characters.
     * Real UPI RRNs are 12 digits; we use more randomness so a collision is practically impossible.
     * If one ever happened, the UNIQUE index on payments.rrn (H5) would refuse it, never double-pay.
     */
    static String newRrn() {
        byte[] bytes = new byte[8]; // 8 bytes = 16 hex characters.
        // SecureRandom fills the array with unpredictable bytes.
        RANDOM.nextBytes(bytes);
        // Hex text is easy to read in logs and safe in a web address.
        return "HX" + HexFormat.of().withUpperCase().formatHex(bytes);
    }
}
