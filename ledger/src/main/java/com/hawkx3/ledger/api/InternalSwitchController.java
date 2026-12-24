/*
 * InternalSwitchController.java - the door the UPI switch uses to deliver inward payments.
 *
 *   POST /internal/switch/inward   {rrn, toAccount, amountPaise, payerVpa, originalRrn}
 *     200 {"result": "ACCEPTED" | "REJECTED", "reason": ..., "paymentId": ...}
 *     503 = "try again later" (e.g. the refunded payment is still PENDING here)
 *     500 = we crashed; the switch keeps the payment and delivers it again.
 * Why "internal": only the switch should call this. Honest limit: there is no network
 *   authentication yet (no mTLS or signature). A real bank would require one.
 * Safe to change: the path, together with src/hawk/switch/app.py.
 */
package com.hawkx3.ledger.api;

import com.hawkx3.ledger.service.CrashPoints;
import com.hawkx3.ledger.service.CrashPoints.Point;
import com.hawkx3.ledger.service.InwardService;
import com.hawkx3.ledger.service.InwardService.InwardRequest;
import com.hawkx3.ledger.service.InwardService.InwardResult;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

// @RestController = this class answers HTTP requests; whatever a method returns is sent back as JSON.
@RestController
// The UPI switch calls this address when another bank sends money to one of our customers.
public class InternalSwitchController {

    // The rules for money coming in.
    private final InwardService inward;
    // Test hook: lets a test crash us at an exact step. Off in normal use.
    private final CrashPoints crash;

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public InternalSwitchController(InwardService inward, CrashPoints crash) {
        // Keep them in fields, so the methods below can use them.
        this.inward = inward;
        this.crash = crash;
    }

    // Answers HTTP POST: the caller wants something done or created.
    @PostMapping("/internal/switch/inward")
    // The switch repeats this call until it gets an answer, so receive() must be safe to repeat.
    public InwardResult receive(@RequestBody InwardRequest req) {
        InwardResult result = inward.receive(req); // Its own transaction, already COMMITTED when this returns.
        crash.reached(Point.INWARD_AFTER_TX); // Test hook: saved, but the switch never hears back (it will resend).
        // ACCEPTED or REJECTED. The switch stops sending once it has this.
        return result;
    }
}
