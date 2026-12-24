/*
 * SettlementService.java - posts ONE settlement journal per cycle (ARCHITECTURE.md 4.3 and 9.4).
 *
 * What this file does, in one transaction:
 *   1. Lock the cycle number, so two calls for the same cycle take turns.
 *   2. Already settled? Same file and totals = return the first answer (safe retry).
 *      Anything different = 409 Conflict (a cycle is settled once, by one file).
 *   3. Build the settlementCycle recipe (JournalRecipe.java) and post it.
 *   4. Save the settlement_postings row that marks the cycle as done.
 * Who calls it: the reconciliation engine (src/hawk/recon), AFTER it has matched the file, via
 *   POST /internal/settlement/post. Reconciliation itself cannot write the ledger: it asks.
 * Why the totals come from the caller: only reconciliation knows which file lines it matched.
 *   The ledger still checks the shape (matched <= file, H1) and refuses anything odd.
 * Safe to change: messages. CAREFUL: keep lock -> check -> write, in that order.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.JournalRecipe;
import com.hawkx3.ledger.repository.LedgerRepository;
import com.hawkx3.ledger.repository.SettlementRepository;
import com.hawkx3.ledger.repository.SettlementRepository.Posting;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.Optional;
import java.util.UUID;

// @Service = business rules live here. Spring makes one object at startup and shares it.
@Service
// Settlement = once per cycle the banks pay each other only the difference.
public class SettlementService {

    /** What reconciliation sends. JSON names are camelCase (Java style). */
    public record SettlementRequest(Integer cycle, String fileSha256, long matchedOutwardPaise, long matchedInwardPaise,
                                    long fileOutwardPaise, long fileInwardPaise) {}

    /** Our answer. alreadyPosted = true when this was a harmless repeat. */
    public record SettlementResult(int cycle, UUID journalId, boolean alreadyPosted) {}

    // Reads and writes settlement postings and adjustments.
    private final SettlementRepository repo;
    // Writes journals and reads accounts and balances.
    private final LedgerRepository ledger;

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public SettlementService(SettlementRepository repo, LedgerRepository ledger) {
        // Keep them in fields, so the method below can use them.
        this.repo = repo;
        this.ledger = ledger;
    }

    @Transactional // CAREFUL: the journal and its posting row commit together, or not at all.
    // Safe to repeat: a cycle can be settled only once.
    public SettlementResult post(SettlementRequest r) {
        // ---- 0. Check the message itself (400 for nonsense).
        if (r.cycle() == null || r.cycle() < 1) throw new IllegalArgumentException("cycle must be 1 or more");
        if (r.fileSha256() == null || !r.fileSha256().matches("[0-9a-f]{64}")) { // 64 lower-case hex characters.
            // Becomes HTTP 400.
            throw new IllegalArgumentException("fileSha256 must be a SHA-256 hex string");
        }
        if (r.fileOutwardPaise() == 0 && r.fileInwardPaise() == 0) { // An empty file moves no money.
            // An empty file would make an empty journal, which rule H1 forbids.
            throw new IllegalArgumentException("nothing to settle: the file moved no money");
        }

        // ---- 1. Take turns per cycle.
        repo.lockCycle(r.cycle());

        // ---- 2. Already settled?
        Optional<Posting> done = repo.findPosting(r.cycle());
        // This cycle was settled before. Is it the same request again?
        if (done.isPresent()) {
            // Compare with what is saved.
            Posting p = done.get();
            // The same file and the same outward total...
            boolean same = p.fileSha256().equals(r.fileSha256()) && p.matchedOutward() == r.matchedOutwardPaise()
                    // ...the same inward total and file totals...
                    && p.matchedInward() == r.matchedInwardPaise() && p.fileOutward() == r.fileOutwardPaise()
                    // ...every one must be equal.
                    && p.fileInward() == r.fileInwardPaise();
            if (same) return new SettlementResult(p.cycle(), p.journalId(), true); // Safe repeat: same answer.
            // A settled cycle must never change quietly.
            throw new LedgerErrors.Conflict("cycle " + r.cycle() + " is already settled with different values");
        }
        if (repo.fileAlreadyUsed(r.fileSha256())) { // The same file must not settle two cycles.
            // The same file under another cycle number: somebody mixed up files.
            throw new LedgerErrors.Conflict("this settlement file already settled another cycle");
        }

        // ---- 3. Build and post the journal. settlementCycle() refuses matched > file (400).
        JournalRecipe recipe = JournalRecipe.settlementCycle(r.matchedOutwardPaise(), r.matchedInwardPaise(),
                // The recipe also handles the part of the file that we cannot explain (suspense).
                r.fileOutwardPaise(), r.fileInwardPaise());
        UUID journalId = ledger.postJournal(null, recipe); // No payment: settlement covers many payments at once.

        // ---- 4. Mark the cycle as settled.
        repo.insertPosting(new Posting(r.cycle(), r.fileSha256(), journalId, r.matchedOutwardPaise(),
                // Remember every total, so a repeat can be compared.
                r.matchedInwardPaise(), r.fileOutwardPaise(), r.fileInwardPaise()));
        // false = settled just now, not a repeat.
        return new SettlementResult(r.cycle(), journalId, false);
    }
}
