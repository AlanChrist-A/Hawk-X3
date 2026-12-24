/*
 * InternalRiskController.java - the one door the risk engine has into the ledger (Phase 12).
 *
 *   POST /internal/risk/debit-block   {accountId, blocked}
 *     200 the account (status DEBIT_BLOCKED or ACTIVE)   400 bad input   422 unknown, system or closed account
 * What a block does: the account can still RECEIVE money but cannot send it. It is reversible (blocked: false).
 * CAREFUL: this door can never move, reverse or change money (ARCHITECTURE.md 12.6). Do not add such a thing here.
 * Honest limit: like the other /internal paths, there is no authentication. Keep it on localhost.
 */
package com.hawkx3.ledger.api;

import com.hawkx3.ledger.service.AccountService;
import com.hawkx3.ledger.service.AccountView;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

import java.util.UUID;

// @RestController = this class answers HTTP requests; whatever a method returns is sent back as JSON.
@RestController
// CAREFUL: blocking accounts is powerful and there is no login here. Only 127.0.0.1 can reach it.
public class InternalRiskController {

    /** JSON body. Boolean (not boolean), so a forgotten "blocked" is an error and not a silent "unblock". */
    public record DebitBlockRequest(UUID accountId, Boolean blocked) {}

    // The rules for accounts.
    private final AccountService accounts;

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public InternalRiskController(AccountService accounts) {
        // Keep them in fields, so the methods below can use them.
        this.accounts = accounts;
    }

    // Answers HTTP POST: the caller wants something done or created.
    @PostMapping("/internal/risk/debit-block")
    // Called by the risk worker when the model finds a mule, and by the reviewer to undo it.
    public AccountView debitBlock(@RequestBody DebitBlockRequest req) {
        // Both fields must be sent. A missing "blocked" must never be guessed.
        if (req.accountId() == null || req.blocked() == null) {
            // ApiErrorHandler turns this into HTTP 400.
            throw new IllegalArgumentException("accountId and blocked are required");
        }
        return accounts.setDebitBlock(req.accountId(), req.blocked()); // Safe to repeat: the second call changes nothing.
    }
}
