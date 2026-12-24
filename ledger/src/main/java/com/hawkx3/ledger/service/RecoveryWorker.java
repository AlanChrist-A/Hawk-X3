/*
 * RecoveryWorker.java - finishes PENDING outward payments whose result is unknown (ARCHITECTURE.md 5.5).
 *
 * What this file does, every few seconds (runOnce):
 *   1. CLAIM a batch of due PENDING outward payments (FOR UPDATE SKIP LOCKED + backoff lease),
 *      so two workers never handle the same payment at the same time.
 *   2. For each one, ASK the switch for the RRN's status (no transaction open while waiting).
 *   3. DECIDE with RecoveryDecision: POST, REVERSE, VOID or WAIT.
 *   4. VOID when the safe window has passed and the switch has never seen the RRN; the VOID
 *      answer then decides POST or REVERSE for certain.
 *   5. Finish through PaymentResolver (the same code the live request uses).
 * Why it exists: crashes and timeouts leave payments PENDING with the customer already
 *   debited. Without recovery that money would be stuck forever.
 * CAREFUL: recovery never guesses. No answer = stay PENDING and look again later (with
 *   exponential backoff), plus a STUCK warning in the log once a payment is too old.
 * Who uses it: Spring's scheduler (when hawk.recovery.enabled=true) and the tests (runOnce()).
 * Safe to change: the CHANGE ME settings in application.yaml (hawk.recovery.*).
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.RecoveryDecision;
import com.hawkx3.ledger.core.RecoveryDecision.Action;
import com.hawkx3.ledger.core.RecoveryDecision.SwitchStatus;
import com.hawkx3.ledger.core.RecoveryDecision.VoidResult;
import com.hawkx3.ledger.repository.PaymentRepository;
import com.hawkx3.ledger.repository.PaymentRepository.DuePayment;
import com.hawkx3.ledger.service.CrashPoints.Point;
import com.hawkx3.ledger.switchclient.SwitchClient;
import com.hawkx3.ledger.switchclient.SwitchClient.SwitchUnavailable;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled; // Runs a method on a timer.
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.Duration;
import java.util.List;

@Component
public class RecoveryWorker {

    private static final Logger log = LoggerFactory.getLogger(RecoveryWorker.class);

    /** What one run did, for tests and logs. */
    public record Report(int claimed, int posted, int reversed, int voided, int waiting) {}

    private final PaymentRepository paymentsDb;
    private final SwitchClient switchClient;
    private final PaymentResolver resolver;
    private final CrashPoints crash;
    private final TransactionTemplate tx;
    private final boolean enabled; // false = only runs when a test calls runOnce().
    private final int batchSize; // How many payments one run claims.
    private final Duration voidAfter; // The safe window before a VOID.
    private final Duration alertAfter; // When a still-PENDING payment is logged as STUCK.
    private final Duration backoffBase; // First wait between checks; doubles each time.
    private final Duration backoffMax; // Longest wait between checks.

    public RecoveryWorker(PaymentRepository paymentsDb, SwitchClient switchClient, PaymentResolver resolver,
                          CrashPoints crash, PlatformTransactionManager txManager,
                          @Value("${hawk.recovery.enabled:true}") boolean enabled,
                          @Value("${hawk.recovery.batch-size:50}") int batchSize,
                          @Value("${hawk.recovery.void-after:60s}") Duration voidAfter,
                          @Value("${hawk.recovery.alert-after:15m}") Duration alertAfter,
                          @Value("${hawk.recovery.backoff-base:1s}") Duration backoffBase,
                          @Value("${hawk.recovery.backoff-max:60s}") Duration backoffMax) {
        this.paymentsDb = paymentsDb;
        this.switchClient = switchClient;
        this.resolver = resolver;
        this.crash = crash;
        this.tx = new TransactionTemplate(txManager);
        this.enabled = enabled;
        this.batchSize = batchSize;
        this.voidAfter = voidAfter;
        this.alertAfter = alertAfter;
        this.backoffBase = backoffBase;
        this.backoffMax = backoffMax;
    }

    /** The timer. fixedDelay = wait this long AFTER a run ends before starting the next, so runs never overlap. */
    @Scheduled(fixedDelayString = "${hawk.recovery.every:2s}", initialDelayString = "${hawk.recovery.every:2s}")
    void tick() {
        if (!enabled) return; // Tests switch the timer off and call runOnce() themselves.
        try {
            Report r = runOnce();
            if (r.claimed() > 0) log.info("recovery: {}", r);
        } catch (RuntimeException e) { // One bad run must not stop future runs (e.g. database restarting).
            log.error("recovery run failed", e);
        }
    }

    /** One pass over the due payments. Safe to call from many threads or app instances at once. */
    public Report runOnce() {
        // ---- 1. Claim (short transaction; the lease outlives it).
        List<DuePayment> due = tx.execute(status -> paymentsDb.claimDuePending(batchSize, backoffBase, backoffMax));
        int posted = 0, reversed = 0, voided = 0, waiting = 0;
        for (DuePayment p : due) {
            // ---- 2. Ask (no transaction open).
            SwitchStatus status = switchClient.status(p.rrn()); // UNREACHABLE on any trouble.
            Duration age = Duration.ofMillis((long) (p.ageSeconds() * 1000));
            // ---- 3. Decide.
            Action action = RecoveryDecision.decide(status, age, voidAfter);
            String why = "recovery: switch status " + status;
            if (action == Action.VOID) { // ---- 4. Block the RRN forever, then the answer is final.
                try {
                    VoidResult v = switchClient.voidRrn(p.rrn());
                    voided++;
                    crash.reached(Point.RECOVERY_AFTER_VOID); // Test hook: VOID done, our transaction not run.
                    action = RecoveryDecision.afterVoid(v);
                    why = "recovery: VOID answered " + v;
                } catch (SwitchUnavailable e) { // No answer to the VOID: still unknown.
                    action = Action.WAIT;
                }
            }
            // ---- 5. Finish (each in its own short transaction).
            switch (action) {
                case POST -> { if (resolver.post(p.id(), why)) posted++; }
                case REVERSE -> { if (resolver.reverse(p.id(), status == SwitchStatus.FAILED ? "SWITCH_FAILED" : "VOIDED")) reversed++; }
                case WAIT, VOID -> {
                    waiting++;
                    if (age.compareTo(alertAfter) >= 0) { // Too old: a person should look at it.
                        log.warn("STUCK outward payment {} rrn {} still PENDING after {} (attempt {}, switch {})",
                                p.id(), p.rrn(), age, p.attempts(), status);
                    }
                }
            }
        }
        return new Report(due.size(), posted, reversed, voided, waiting);
    }
}
