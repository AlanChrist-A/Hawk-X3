/*
 * PaymentController.java - HTTP endpoints for payments (ARCHITECTURE.md section 7).
 *
 *   POST /v1/payments              create a payment. Needs the Idempotency-Key header.
 *                                  type ON_US -> PaymentService, type OUTWARD -> OutwardPaymentService.
 *                                  201 POSTED/FAILED, 202 PENDING (ask again later), 200 REVERSED.
 *   GET  /v1/payments/{id}         status and journals
 *   POST /v1/payments/{id}/refund  full refund of an on-us payment
 *
 * Idempotency-Key = a unique ID the CALLER makes for one payment attempt. If the network
 *   drops our reply, the caller resends with the same key and gets the same payment back
 *   (in its CURRENT state), instead of paying twice. A replay carries "Idempotent-Replayed: true".
 * Safe to change: paths and headers, together with ARCHITECTURE.md sections 5.6 and 7.
 */
package com.hawkx3.ledger.api;

import com.hawkx3.ledger.service.LedgerErrors;
import com.hawkx3.ledger.service.OutwardPaymentService;
import com.hawkx3.ledger.service.PaymentOutcome;
import com.hawkx3.ledger.service.PaymentRequest;
import com.hawkx3.ledger.service.PaymentService;
import com.hawkx3.ledger.service.PaymentView;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader; // Reads a request header. Missing required header = 400.
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.UUID;

// @RestController = this class answers HTTP requests; whatever a method returns is sent back as JSON.
@RestController
// Every address in this class starts with this path.
@RequestMapping("/v1/payments")
// The front door for payments. Customers' apps call this.
public class PaymentController {

    private final PaymentService payments; // On-us payments and refunds.
    private final OutwardPaymentService outward; // Payments to other banks.

    // Two services: one for payments inside our bank, one for payments that leave it.
    public PaymentController(PaymentService payments, OutwardPaymentService outward) {
        // Keep them in fields, so the methods below can use them.
        this.payments = payments;
        this.outward = outward;
    }

    // Answers HTTP POST: the caller wants something done or created.
    @PostMapping
    // The Idempotency-Key header is required: without it a retry could pay twice.
    public ResponseEntity<PaymentView> create(@RequestHeader("Idempotency-Key") String idempotencyKey,
                                              @RequestBody PaymentRequest req) {
        PaymentOutcome out = switch (req.type() == null ? "" : req.type()) { // Route by payment type.
            // Both people bank with us: no network needed.
            case "ON_US" -> payments.payOnUs(idempotencyKey, req);
            // The receiver is at another bank: this goes through the UPI switch.
            case "OUTWARD" -> outward.pay(idempotencyKey, req);
            default -> throw new LedgerErrors.UnsupportedType(req.type()); // INWARD only arrives from the switch.
        };
        ResponseEntity.BodyBuilder reply = ResponseEntity.status(out.httpStatus()); // 201, 202 or 200 by state.
        if (out.replayed()) reply.header("Idempotent-Replayed", "true"); // Tell the caller nothing new happened.
        // The body is the payment as it is now.
        return reply.body(out.payment());
    }

    // Answers HTTP GET: only reads, changes nothing.
    @GetMapping("/{id}")
    // Look up one payment by its id.
    public ResponseEntity<PaymentView> get(@PathVariable UUID id) {
        return ResponseEntity.of(payments.find(id)); // 200 or 404.
    }

    /** Full refund of a POSTED on-us payment. Calling it again returns the refunded payment unchanged. */
    @PostMapping("/{id}/refund")
    // Give the money back. Safe to call twice.
    public PaymentView refund(@PathVariable UUID id) {
        return payments.refund(id); // 200, or 404 / 422 via ApiErrorHandler.
    }
}
