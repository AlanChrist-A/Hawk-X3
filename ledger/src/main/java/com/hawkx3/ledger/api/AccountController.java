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

// @RestController = this class answers HTTP requests; whatever a method returns is sent back as JSON.
@RestController
@RequestMapping("/v1/accounts") // Every path below starts with this.
// A controller stays thin: read the request, call the service, choose the HTTP code. No money rules here.
public class AccountController {

    /** JSON body of POST /v1/accounts. openingDepositPaise may be left out (= 0). */
    public record OpenAccountRequest(String name, String kind, Long openingDepositPaise) {}

    // The rules for accounts.
    private final AccountService accounts;

    // Constructor. Spring passes these helpers in at startup (dependency injection); we never create them ourselves.
    public AccountController(AccountService accounts) {
        // Keep them in fields, so the methods below can use them.
        this.accounts = accounts;
    }

    // Answers HTTP POST: the caller wants something done or created.
    @PostMapping
    // @RequestBody = Spring turns the JSON of the request into this Java record.
    public ResponseEntity<AccountView> open(@RequestBody OpenAccountRequest req) {
        long deposit = req.openingDepositPaise() == null ? 0 : req.openingDepositPaise(); // Missing = no deposit.
        // The service checks the input, creates the account and posts the opening deposit.
        AccountView created = accounts.open(req.name(), req.kind(), deposit);
        return ResponseEntity.created(URI.create("/v1/accounts/" + created.id())).body(created); // 201 + Location header.
    }

    // Answers HTTP GET: only reads, changes nothing.
    @GetMapping("/{id}")
    // @PathVariable = the {id} part of the address.
    public ResponseEntity<AccountView> get(@PathVariable UUID id) {
        return ResponseEntity.of(accounts.find(id)); // 200 with the account, or 404 if empty.
    }

    // Answers HTTP GET: only reads, changes nothing.
    @GetMapping("/{id}/statement")
    // A statement is read page by page: "give me the lines after number afterSeq".
    public ResponseEntity<List<StatementLine>> statement(@PathVariable UUID id,
                                                         @RequestParam(defaultValue = "0") long afterSeq, // Start after this line.
                                                         @RequestParam(defaultValue = "100") int limit) { // CHANGE ME: default page size.
        if (accounts.find(id).isEmpty()) return ResponseEntity.notFound().build(); // 404 for unknown accounts.
        // 200 OK with the list. An empty list means there is nothing newer.
        return ResponseEntity.ok(accounts.statement(id, afterSeq, limit));
    }
}
