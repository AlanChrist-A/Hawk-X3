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

// @Service = business rules live here. Spring makes one object at startup and shares it.
@Service
// A correction fixes a difference found by reconciliation, always with a new journal.
public class AdjustmentService {

    /** What the caller sends. debitCode / creditCode are 4-digit system account codes, e.g. "5100". */
    public record AdjustmentRequest(String reference, String rrn, String breakType, String debitCode,
                                    String creditCode, long amountPaise, String reason) {}

    /** Our answer. alreadyPosted = true when this was a harmless repeat. */
    public record AdjustmentResult(String reference, UUID journalId, boolean alreadyPosted) {}

    /** Break types that may be adjusted (same list as the recon.breaks CHECK in V6, minus TIMING). */
    private static final Set<String> BREAK_TYPES = Set.of("MISSING_IN_SETTLEMENT", "MISSING_IN_NETWORK",
            "MISSING_IN_LEDGER", "UNKNOWN_SETTLEMENT", "AMOUNT_MISMATCH", "STATUS_MISMATCH", "DUPLICATE");

    // Reads and writes settlement postings and adjustments.
    private final SettlementRepository repo;
    // Writes journals and reads accounts and balances.
    private final LedgerRepository ledger;

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public AdjustmentService(SettlementRepository repo, LedgerRepository ledger) {
        // Keep them in fields, so the methods below can use them.
        this.repo = repo;
        this.ledger = ledger;
    }

    @Transactional // CAREFUL: the journal and its adjustments row commit together.
    // Safe to repeat: the same reference with the same values is posted only once.
    public AdjustmentResult adjust(AdjustmentRequest r) {
        // ---- 1. Check the request (400 for anything wrong).
        if (r.reference() == null || r.reference().isBlank() || r.reference().length() > 100) {
            // The reference is the caller's own id for this correction.
            throw new IllegalArgumentException("reference must be 1-100 characters");
        }
        // The RRN is optional, but when it is given it must look sensible.
        if (r.rrn() != null && (r.rrn().isBlank() || r.rrn().length() > 40)) throw new IllegalArgumentException("rrn must be 1-40 characters");
        if (!BREAK_TYPES.contains(r.breakType())) { // TIMING is not a mistake: it clears by itself.
            // Only known kinds, so reports can group them.
            throw new IllegalArgumentException("breakType must be one of " + BREAK_TYPES);
        }
        String reason = r.reason() == null ? "" : r.reason().strip(); // Ignore spaces around the text.
        if (reason.length() < 10 || reason.length() > 500) { // CAREFUL: "fix" is not an audit trail.
            // A bank correction without a reason cannot be checked later, so a short word is not enough.
            throw new IllegalArgumentException("reason must be 10-500 characters and say why");
        }
        SystemAccount debit = SystemAccount.byCode(r.debitCode()); // Unknown code -> 400.
        // Turns "1900" into the account. An unknown code stops here.
        SystemAccount credit = SystemAccount.byCode(r.creditCode());
        Money amount = Money.ofPaise(r.amountPaise()); // H3: above zero.
        JournalRecipe recipe = JournalRecipe.adjustment(debit, credit, amount); // Refuses a journal without 1900.

        // ---- 2. Take turns per reference.
        repo.lockReference(r.reference());

        // ---- 3. Seen it?
        Optional<Adjustment> seen = repo.findAdjustment(r.reference());
        // This reference was used before. Is it the same correction again?
        if (seen.isPresent()) {
            // Compare with what is saved.
            Adjustment a = seen.get();
            // Every value must be equal...
            boolean same = a.debitCode().equals(r.debitCode()) && a.creditCode().equals(r.creditCode())
                    // ...including amount and kind.
                    && a.amountPaise() == r.amountPaise() && a.breakType().equals(r.breakType());
            if (same) return new AdjustmentResult(a.reference(), a.journalId(), true); // Safe repeat.
            // Same reference, other values: one of the two is a mistake. A person must look.
            throw new LedgerErrors.Conflict("adjustment reference '" + r.reference() + "' was already used with other values");
        }

        // ---- 4. Post and record.
        UUID journalId = ledger.postJournal(null, recipe); // Not tied to one payment.
        // Save the correction next to its journal.
        repo.insertAdjustment(new Adjustment(r.reference(), r.rrn(), r.breakType(), journalId,
                r.debitCode(), r.creditCode(), r.amountPaise(), reason));
        // false = this is new, not a repeat.
        return new AdjustmentResult(r.reference(), journalId, false);
    }
}
