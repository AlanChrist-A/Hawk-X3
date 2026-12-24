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

@RestController
public class InternalSwitchController {

    private final InwardService inward;
    private final CrashPoints crash;

    public InternalSwitchController(InwardService inward, CrashPoints crash) {
        this.inward = inward;
        this.crash = crash;
    }

    @PostMapping("/internal/switch/inward")
    public InwardResult receive(@RequestBody InwardRequest req) {
        InwardResult result = inward.receive(req); // Its own transaction, already COMMITTED when this returns.
        crash.reached(Point.INWARD_AFTER_TX); // Test hook: saved, but the switch never hears back (it will resend).
        return result;
    }
}
