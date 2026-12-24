/*
 * AccountService.java - opens accounts and reads balances and statements.
 *
 * What this file does: business rules for accounts (which kinds a client may create, the
 *   simulated opening deposit) on top of LedgerRepository's SQL.
 * Who uses it: api/AccountController, tests and (later) the bank simulator.
 * Safe to change: name/limit rules. Money still moves only through JournalRecipe.
 */
package com.hawkx3.ledger.service;

import com.hawkx3.ledger.core.JournalRecipe;
import com.hawkx3.ledger.core.Money;
import com.hawkx3.ledger.repository.LedgerRepository;
import org.springframework.stereotype.Service; // Marks a Spring-managed business-logic class.
import org.springframework.transaction.annotation.Transactional; // Wraps a method in BEGIN ... COMMIT.

import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

@Service
public class AccountService {

    private static final Set<String> CLIENT_KINDS = Set.of("CUSTOMER", "MERCHANT"); // SYSTEM accounts come only from migrations.
    private static final int MAX_STATEMENT_LINES = 1_000; // CHANGE ME: biggest page a caller may ask for.

    private final LedgerRepository ledger;

    public AccountService(LedgerRepository ledger) {
        this.ledger = ledger;
    }

    /**
     * Opens a customer or merchant account. If openingDepositPaise > 0, also posts a simulated
     * opening deposit (DR 1000 RBI Settlement, CR the new account) in the SAME transaction,
     * so the account never exists half-funded.
     */
    @Transactional // All or nothing: account, balance row and deposit journal.
    public AccountView open(String name, String kind, long openingDepositPaise) {
        if (name == null || name.isBlank() || name.length() > 100) { // Keep names short and present.
            throw new IllegalArgumentException("name must be 1-100 characters");
        }
        if (kind == null || !CLIENT_KINDS.contains(kind)) { // CAREFUL: clients may never create SYSTEM accounts.
            throw new IllegalArgumentException("kind must be CUSTOMER or MERCHANT");
        }
        if (openingDepositPaise < 0) { // Zero = empty account; negative makes no sense.
            throw new IllegalArgumentException("openingDepositPaise cannot be negative");
        }
        UUID id = UUID.randomUUID();
        ledger.insertAccount(id, name, kind);
        if (openingDepositPaise > 0) {
            ledger.postJournal(null, JournalRecipe.openingDeposit(id, Money.ofPaise(openingDepositPaise)));
        }
        return ledger.findAccount(id).orElseThrow(); // Read back what the database stored.
    }

    /** Phase 12: stops (or allows again) outgoing payments of one account. Never touches money. */
    @Transactional
    public AccountView setDebitBlock(UUID id, boolean blocked) {
        if (!ledger.setDebitBlock(id, blocked)) throw new LedgerErrors.UnknownAccount(id);
        return ledger.findAccount(id).orElseThrow();
    }

    /** The account with its current balance, or empty if unknown. */
    @Transactional(readOnly = true) // readOnly = a hint that nothing is written.
    public Optional<AccountView> find(UUID id) {
        return ledger.findAccount(id);
    }

    /** Statement lines after afterSeq, oldest first, at most limit lines. */
    @Transactional(readOnly = true)
    public List<StatementLine> statement(UUID id, long afterSeq, int limit) {
        if (limit < 1 || limit > MAX_STATEMENT_LINES) {
            throw new IllegalArgumentException("limit must be 1-" + MAX_STATEMENT_LINES);
        }
        return ledger.statement(id, Math.max(0, afterSeq), limit);
    }
}
