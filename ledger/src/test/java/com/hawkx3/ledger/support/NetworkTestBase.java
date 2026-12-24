/*
 * NetworkTestBase.java - shared setup and helpers for the Phase 3 tests (switch, recovery, crashes).
 *
 * What it gives each test: the real services, the switch's admin controls, owner SQL for
 *   checks, fresh accounts, and recoverUntilFinal() which runs recovery like the real timer would.
 * Cleanup: every test starts and ends with no switch faults and no armed crash point,
 *   so one test can never leak a failure into the next.
 */
package com.hawkx3.ledger.support;

import com.hawkx3.ledger.TestcontainersConfiguration.OwnerDb;
import com.hawkx3.ledger.core.PaymentState;
import com.hawkx3.ledger.service.AccountService;
import com.hawkx3.ledger.service.CrashPoints;
import com.hawkx3.ledger.service.OutwardPaymentService;
import com.hawkx3.ledger.service.PaymentOutcome;
import com.hawkx3.ledger.service.PaymentRequest;
import com.hawkx3.ledger.service.PaymentService;
import com.hawkx3.ledger.service.PaymentView;
import com.hawkx3.ledger.service.RecoveryWorker;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;

import java.time.Duration;
import java.time.Instant;
import java.util.UUID;

public abstract class NetworkTestBase {

    @Autowired protected AccountService accounts; // Opens accounts, reads balances.
    @Autowired protected PaymentService payments; // On-us payments, refunds, reads.
    @Autowired protected OutwardPaymentService outward; // Payments to other banks.
    @Autowired protected RecoveryWorker recovery; // Finishes PENDING payments.
    @Autowired protected CrashPoints crash; // Arms simulated crashes.
    @Autowired protected OwnerDb owner; // Direct SQL as the owner, for checks.
    @Value("${hawk.switch.base-url}") String switchUrl; // The switch container's address.
    protected SwitchAdmin sw; // Switch controls and truth.

    @BeforeEach
    void cleanStart() {
        sw = new SwitchAdmin(switchUrl);
        sw.clearFaults(); // Normal network.
        crash.disarm(); // No crash armed.
    }

    @AfterEach
    void cleanEnd() {
        sw.clearFaults();
        crash.disarm();
    }

    /** A fresh customer account with a simulated opening deposit. */
    protected UUID customer(long openingPaise) {
        return accounts.open("phase3 test customer", "CUSTOMER", openingPaise).id();
    }

    protected long balance(UUID id) {
        return accounts.find(id).orElseThrow().balancePaise();
    }

    protected static String key() {
        return "p3-" + UUID.randomUUID(); // A unique Idempotency-Key.
    }

    /** An outward payment request to someone at another bank. */
    protected static PaymentRequest outwardReq(UUID from, long paise) {
        return new PaymentRequest("OUTWARD", from, null, paise, "priya@otherbank");
    }

    protected PaymentOutcome payOut(String key, UUID from, long paise) {
        return outward.pay(key, outwardReq(from, paise));
    }

    protected PaymentView payment(UUID id) {
        return payments.find(id).orElseThrow();
    }

    /** The only payment ever sent from this (fresh) account. Used when the call itself "crashed". */
    protected UUID onlyPaymentFrom(UUID account) {
        return owner.sql().sql("SELECT id FROM payments WHERE from_account = ?").param(account).query(UUID.class).single();
    }

    /**
     * Runs recovery, the way the real timer would, until the payment is no longer PENDING.
     * Fails the test if that takes longer than the timeout.
     */
    protected PaymentView recoverUntilFinal(UUID paymentId, Duration timeout) throws InterruptedException {
        Instant end = Instant.now().plus(timeout);
        while (Instant.now().isBefore(end)) {
            recovery.runOnce();
            PaymentView p = payment(paymentId);
            if (p.state() != PaymentState.PENDING) return p;
            Thread.sleep(100); // Test settings: backoff 100 ms .. 500 ms, safe window 2 s.
        }
        throw new AssertionError("payment " + paymentId + " still PENDING after " + timeout);
    }
}
