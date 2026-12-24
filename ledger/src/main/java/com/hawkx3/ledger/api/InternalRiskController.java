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

@RestController
public class InternalRiskController {

    /** JSON body. Boolean (not boolean), so a forgotten "blocked" is an error and not a silent "unblock". */
    public record DebitBlockRequest(UUID accountId, Boolean blocked) {}

    private final AccountService accounts;

    public InternalRiskController(AccountService accounts) {
        this.accounts = accounts;
    }

    @PostMapping("/internal/risk/debit-block")
    public AccountView debitBlock(@RequestBody DebitBlockRequest req) {
        if (req.accountId() == null || req.blocked() == null) {
            throw new IllegalArgumentException("accountId and blocked are required");
        }
        return accounts.setDebitBlock(req.accountId(), req.blocked()); // Safe to repeat: the second call changes nothing.
    }
}
