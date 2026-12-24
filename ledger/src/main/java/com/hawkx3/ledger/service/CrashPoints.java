/*
 * CrashPoints.java - named places where a test can make the app "crash" on purpose.
 *
 * What this file does: the payment code calls crash.reached(Point.X) at each point of the
 *   crash map (ARCHITECTURE.md 5.8). Normally that does nothing. A test can arm ONE point;
 *   the next time the code reaches it, a SimulatedCrash is thrown, exactly as if the
 *   process died there: an open transaction rolls back, and nothing after that point runs.
 * Why it exists: a real kill -9 lands at a random moment. Hooks let a test hit EVERY point,
 *   every time, in seconds. (Phase 3 also has one real kill test: src/hawk/phase3/kill_test.py.)
 * Who uses it: OutwardPaymentService, PaymentResolver, InwardService, RecoveryWorker, the
 *   internal switch controller, and the crash-map tests.
 * CAREFUL: arming is refused unless hawk.crash-points.enabled=true (tests only), so the real
 *   app can never be crashed through this class.
 */
package com.hawkx3.ledger.service;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.util.concurrent.atomic.AtomicReference; // A thread-safe box holding one value.

// @Component = Spring makes one object of this class at startup and gives it to whoever needs it.
@Component
public class CrashPoints {

    /** Every point of the Phase 3 crash map. */
    public enum Point {
        OUTWARD_IN_TX1, // Inside TX1 (debit written, not committed yet). Expect: rollback, nothing saved.
        OUTWARD_AFTER_TX1, // TX1 committed, switch NOT called yet. Expect: status NOT_FOUND -> VOID -> REVERSED.
        OUTWARD_AFTER_SWITCH, // Switch answered, TX2 not started. Expect: status SUCCESS -> POSTED (or FAILED -> REVERSED).
        RESOLVE_IN_TX, // Inside TX2 or a recovery transaction. Expect: rollback, still PENDING, recovery finishes it.
        OUTWARD_AFTER_TX2, // Everything committed, reply not sent. Expect: a retry returns the result.
        INWARD_IN_TX, // Inside the inward transaction. Expect: rollback; the switch delivers again.
        INWARD_AFTER_TX, // Inward committed, reply to switch not sent. Expect: re-delivery is a no-op (H5).
        RECOVERY_AFTER_VOID // VOID accepted by the switch, our transaction not run. Expect: next run reverses.
    }

    /** The exception that stands in for "the process died here". */
    public static final class SimulatedCrash extends RuntimeException {
        // The message names the step, so a test can check that it crashed at the right place.
        public SimulatedCrash(Point p) { super("Simulated crash at " + p); }
    }

    private final boolean enabled; // false in the real app.
    private final AtomicReference<Point> armed = new AtomicReference<>(); // The one armed point, or null.

    // Off unless the settings switch it on. Only the tests do that.
    public CrashPoints(@Value("${hawk.crash-points.enabled:false}") boolean enabled) {
        // Remember whether crashing is allowed at all.
        this.enabled = enabled;
    }

    /** Arms one point. The next reached(point) throws, once. */
    public void arm(Point p) {
        // CAREFUL: in normal use nobody can make the bank crash through this class.
        if (!enabled) throw new IllegalStateException("crash points are disabled (hawk.crash-points.enabled=false)");
        // From now on, the next time this step is reached, it crashes.
        armed.set(p);
    }

    /** Disarms everything (tests call this in cleanup). */
    public void disarm() {
        // Forget the planned crash.
        armed.set(null);
    }

    /** Called by the payment code at each point. Throws only if this exact point is armed. */
    public void reached(Point p) {
        // compareAndSet = "if the box holds p, empty it" in one atomic step, so only ONE thread crashes.
        if (enabled && armed.compareAndSet(p, null)) throw new SimulatedCrash(p);
    }
}
