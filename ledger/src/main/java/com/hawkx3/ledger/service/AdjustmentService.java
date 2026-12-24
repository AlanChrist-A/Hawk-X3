/*
 * AdjustmentService.java - fixes a reconciliation break with a NEW journal (ARCHITECTURE.md 9.2, rule 5).
 *
 * What this file does, in one transaction:
 *   1. Check the request: a known break type, two different system accounts, one of them
 *      1900 Suspense, an amount above zero, and a real reason (at least 10 characters).
 *   2. Lock the reference, so two identical calls take turns.
 *   3. Seen this reference before? Same values = return the first answer; else 409 Conflict.
 *   4. Post the ADJUSTMENT journal and save the adjustments row (who, what, why).
 * Why history is never edited: a bank must be able to show what it believed on any day and
 *   why it changed its mind. A correction is a new journal with a reason, never an UPDATE.
 * Who calls it: people, through the recon CLI (uv run python -m hawk.recon adjust ...), via
 *   POST /internal/adjustments.
 * Safe to change: the allowed break types (keep them equal to recon.breaks in V6).
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.JournalRecipe;
import com.hawkx3.ledger.core.Money;
import com.hawkx3.ledger.core.SystemAccount;
import com.hawkx3.ledger.repository.LedgerRepository;
import com.hawkx3.ledger.repository.SettlementRepository;
import com.hawkx3.ledger.repository.SettlementRepository.Adjustment;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.Optional;
import java.util.Set;
import java.util.UUID;

@Service
public class AdjustmentService {

    /** What the caller sends. debitCode / creditCode are 4-digit system account codes, e.g. "5100". */
    public record AdjustmentRequest(String reference, String rrn, String breakType, String debitCode,
                                    String creditCode, long amountPaise, String reason) {}

    /** Our answer. alreadyPosted = true when this was a harmless repeat. */
    public record AdjustmentResult(String reference, UUID journalId, boolean alreadyPosted) {}

    /** Break types that may be adjusted (same list as the recon.breaks CHECK in V6, minus TIMING). */
    private static final Set<String> BREAK_TYPES = Set.of("MISSING_IN_SETTLEMENT", "MISSING_IN_NETWORK",
            "MISSING_IN_LEDGER", "UNKNOWN_SETTLEMENT", "AMOUNT_MISMATCH", "STATUS_MISMATCH", "DUPLICATE");

    private final SettlementRepository repo;
    private final LedgerRepository ledger;

    public AdjustmentService(SettlementRepository repo, LedgerRepository ledger) {
        this.repo = repo;
        this.ledger = ledger;
    }

    @Transactional // CAREFUL: the journal and its adjustments row commit together.
    public AdjustmentResult adjust(AdjustmentRequest r) {
        // ---- 1. Check the request (400 for anything wrong).
        if (r.reference() == null || r.reference().isBlank() || r.reference().length() > 100) {
            throw new IllegalArgumentException("reference must be 1-100 characters");
        }
        if (r.rrn() != null && (r.rrn().isBlank() || r.rrn().length() > 40)) throw new IllegalArgumentException("rrn must be 1-40 characters");
        if (!BREAK_TYPES.contains(r.breakType())) { // TIMING is not a mistake: it clears by itself.
            throw new IllegalArgumentException("breakType must be one of " + BREAK_TYPES);
        }
        String reason = r.reason() == null ? "" : r.reason().strip(); // Ignore spaces around the text.
        if (reason.length() < 10 || reason.length() > 500) { // CAREFUL: "fix" is not an audit trail.
            throw new IllegalArgumentException("reason must be 10-500 characters and say why");
        }
        SystemAccount debit = SystemAccount.byCode(r.debitCode()); // Unknown code -> 400.
        SystemAccount credit = SystemAccount.byCode(r.creditCode());
        Money amount = Money.ofPaise(r.amountPaise()); // H3: above zero.
        JournalRecipe recipe = JournalRecipe.adjustment(debit, credit, amount); // Refuses a journal without 1900.

        // ---- 2. Take turns per reference.
        repo.lockReference(r.reference());

        // ---- 3. Seen it?
        Optional<Adjustment> seen = repo.findAdjustment(r.reference());
        if (seen.isPresent()) {
            Adjustment a = seen.get();
            boolean same = a.debitCode().equals(r.debitCode()) && a.creditCode().equals(r.creditCode())
                    && a.amountPaise() == r.amountPaise() && a.breakType().equals(r.breakType());
            if (same) return new AdjustmentResult(a.reference(), a.journalId(), true); // Safe repeat.
            throw new LedgerErrors.Conflict("adjustment reference '" + r.reference() + "' was already used with other values");
        }

        // ---- 4. Post and record.
        UUID journalId = ledger.postJournal(null, recipe); // Not tied to one payment.
        repo.insertAdjustment(new Adjustment(r.reference(), r.rrn(), r.breakType(), journalId,
                r.debitCode(), r.creditCode(), r.amountPaise(), reason));
        return new AdjustmentResult(r.reference(), journalId, false);
    }
}
