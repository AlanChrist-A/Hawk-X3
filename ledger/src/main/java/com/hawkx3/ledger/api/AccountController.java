/*
 * AccountController.java - HTTP endpoints for accounts (ARCHITECTURE.md section 7).
 *
 *   POST /v1/accounts                  open an account (optional simulated opening deposit)
 *   GET  /v1/accounts/{id}             balance and status
 *   GET  /v1/accounts/{id}/statement   entries in sequence order (?afterSeq=0&limit=100)
 *
 * What this file does: only translates HTTP <-> service calls. No business rules live here.
 * Safe to change: paths and defaults, together with ARCHITECTURE.md section 7.
 */
package com.hawkx3.ledger.api;

import com.hawkx3.ledger.service.AccountService;
import com.hawkx3.ledger.service.AccountView;
import com.hawkx3.ledger.service.StatementLine;
import org.springframework.http.ResponseEntity; // An HTTP response: status + headers + body.
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable; // Reads {id} from the URL.
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody; // Reads the JSON body.
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam; // Reads ?name=value from the URL.
import org.springframework.web.bind.annotation.RestController; // A controller whose return values become JSON.

import java.net.URI;
import java.util.List;
import java.util.UUID;

@RestController
@RequestMapping("/v1/accounts") // Every path below starts with this.
public class AccountController {

    /** JSON body of POST /v1/accounts. openingDepositPaise may be left out (= 0). */
    public record OpenAccountRequest(String name, String kind, Long openingDepositPaise) {}

    private final AccountService accounts;

    public AccountController(AccountService accounts) {
        this.accounts = accounts;
    }

    @PostMapping
    public ResponseEntity<AccountView> open(@RequestBody OpenAccountRequest req) {
        long deposit = req.openingDepositPaise() == null ? 0 : req.openingDepositPaise(); // Missing = no deposit.
        AccountView created = accounts.open(req.name(), req.kind(), deposit);
        return ResponseEntity.created(URI.create("/v1/accounts/" + created.id())).body(created); // 201 + Location header.
    }

    @GetMapping("/{id}")
    public ResponseEntity<AccountView> get(@PathVariable UUID id) {
        return ResponseEntity.of(accounts.find(id)); // 200 with the account, or 404 if empty.
    }

    @GetMapping("/{id}/statement")
    public ResponseEntity<List<StatementLine>> statement(@PathVariable UUID id,
                                                         @RequestParam(defaultValue = "0") long afterSeq, // Start after this line.
                                                         @RequestParam(defaultValue = "100") int limit) { // CHANGE ME: default page size.
        if (accounts.find(id).isEmpty()) return ResponseEntity.notFound().build(); // 404 for unknown accounts.
        return ResponseEntity.ok(accounts.statement(id, afterSeq, limit));
    }
}
