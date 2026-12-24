/*
 * PaymentRequest.java - what a caller asks for in POST /v1/payments.
 *
 * amountPaise is a plain long here on purpose: the service turns it into Money, which
 * refuses zero and negative values (H3) with a clear 400 error.
 *
 * Which fields each type needs:
 *   ON_US    fromAccount + toAccount (both at Hawk), no payeeVpa.
 *   OUTWARD  fromAccount (at Hawk) + payeeVpa (someone at another bank), no toAccount.
 *   INWARD   never through this API: inward payments arrive from the switch on /internal/switch/inward.
 */
package com.hawkx3.ledger.service;

import java.util.UUID;

// record = a small, unchangeable data holder. Spring fills it from the JSON.
public record PaymentRequest(
        String type, // ON_US or OUTWARD.
        UUID fromAccount, // Sender account ID (at Hawk).
        UUID toAccount, // Receiver account ID (at Hawk); null for OUTWARD.
        long amountPaise, // Whole paise.
        String payeeVpa) { // VPA = UPI address at another bank, e.g. priya@otherbank; OUTWARD only.

    /** Short form for on-us payments (no outside payee). */
    public PaymentRequest(String type, UUID fromAccount, UUID toAccount, long amountPaise) {
        // A shorter way to make an on-us request, without an outside receiver.
        this(type, fromAccount, toAccount, amountPaise, null);
    }
}
