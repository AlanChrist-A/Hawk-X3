/*
 * InternalReconController.java - the two doors reconciliation uses to ASK the ledger for journals.
 *
 *   POST /internal/settlement/post  {cycle, fileSha256, matchedOutwardPaise, matchedInwardPaise,
 *                                    fileOutwardPaise, fileInwardPaise}
 *     200 {"cycle", "journalId", "alreadyPosted"}   400 bad input   409 cycle settled differently
 *   POST /internal/adjustments      {reference, rrn, breakType, debitCode, creditCode, amountPaise, reason}
 *     200 {"reference", "journalId", "alreadyPosted"}   400 bad input   409 reference reused
 * Why reconciliation asks instead of writing: its database login is read-only on the ledger
 *   (V6). Every money change still goes through the ledger's own checked code.
 * Honest limit: like /internal/switch/inward, there is no authentication yet. Keep it on localhost.
 */
package com.hawkx3.ledger.api;

import com.hawkx3.ledger.service.AdjustmentService;
import com.hawkx3.ledger.service.AdjustmentService.AdjustmentRequest;
import com.hawkx3.ledger.service.AdjustmentService.AdjustmentResult;
import com.hawkx3.ledger.service.SettlementService;
import com.hawkx3.ledger.service.SettlementService.SettlementRequest;
import com.hawkx3.ledger.service.SettlementService.SettlementResult;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

// @RestController = this class answers HTTP requests; whatever a method returns is sent back as JSON.
@RestController
// "Internal" = called by our own tools (hawk recon), never by customers. CAREFUL: it has no login; only 127.0.0.1 can reach it.
public class InternalReconController {

    // The rules for settling a cycle.
    private final SettlementService settlement;
    // The rules for corrections.
    private final AdjustmentService adjustments;

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public InternalReconController(SettlementService settlement, AdjustmentService adjustments) {
        // Keep them in fields, so the methods below can use them.
        this.settlement = settlement;
        this.adjustments = adjustments;
    }

    // Answers HTTP POST: the caller wants something done or created.
    @PostMapping("/internal/settlement/post")
    // Settle one day's cycle with the network. All checks are in SettlementService.
    public SettlementResult post(@RequestBody SettlementRequest req) {
        return settlement.post(req); // One transaction; safe to call again with the same body.
    }

    // Answers HTTP POST: the caller wants something done or created.
    @PostMapping("/internal/adjustments")
    // Post one correction for a difference that a person investigated.
    public AdjustmentResult adjust(@RequestBody AdjustmentRequest req) {
        return adjustments.adjust(req); // One transaction; safe to call again with the same body.
    }
}
