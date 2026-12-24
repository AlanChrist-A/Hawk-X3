/*
 * ApiErrorHandler.java - turns service errors into clear HTTP responses.
 *
 * What this file does: one place that maps each error type to a status code and a small
 *   JSON body {"error": "CODE", "message": "..."} that callers can act on.
 *     400 BAD_REQUEST                 bad input (zero amount, paying yourself, bad kind ...)
 *     404 UNKNOWN_PAYMENT             no payment with that id (refund)
 *     409 IDEMPOTENCY_KEY_IN_PROGRESS first request with this key is still running (+ Retry-After)
 *     422 UNKNOWN_ACCOUNT / IDEMPOTENCY_KEY_REUSED / UNSUPPORTED_PAYMENT_TYPE / REFUND_NOT_ALLOWED
 *     503 TRY_LATER                   cannot answer safely yet (+ Retry-After); the switch retries
 *   Anything not listed falls back to Spring's defaults (e.g. a missing header = 400).
 * Safe to change: messages and codes, together with the API tests.
 */
package com.hawkx3.ledger.api;

import com.hawkx3.ledger.service.LedgerErrors;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler; // "Call this method when that exception escapes a controller."
import org.springframework.web.bind.annotation.RestControllerAdvice; // Applies to every controller.

// @RestControllerAdvice = this class catches errors thrown by every controller, in one place.
@RestControllerAdvice
// Why one class: every endpoint then answers errors in the same shape: a code for programs, a message for people.
public class ApiErrorHandler {

    /** The JSON error body. */
    public record ApiError(String error, String message) {}

    // Small helper: build the answer from a status, a fixed code and the error's own message.
    private static ResponseEntity<ApiError> reply(HttpStatus status, String code, Exception e) {
        // The caller sees only our message, never a stack trace (that would leak how the code works inside).
        return ResponseEntity.status(status).body(new ApiError(code, e.getMessage()));
    }

    // Runs when any controller lets this error escape.
    @ExceptionHandler(IllegalArgumentException.class)
    ResponseEntity<ApiError> badInput(IllegalArgumentException e) {
        // 400 = your request itself is wrong; sending it again will not help.
        return reply(HttpStatus.BAD_REQUEST, "BAD_REQUEST", e);
    }

    // Runs when any controller lets this error escape.
    @ExceptionHandler(LedgerErrors.UnknownAccount.class)
    ResponseEntity<ApiError> unknownAccount(LedgerErrors.UnknownAccount e) {
        // 422 = the request is readable, but it breaks a rule. Here: no such account.
        return reply(HttpStatus.UNPROCESSABLE_CONTENT, "UNKNOWN_ACCOUNT", e);
    }

    // Runs when any controller lets this error escape.
    @ExceptionHandler(LedgerErrors.KeyReused.class)
    ResponseEntity<ApiError> keyReused(LedgerErrors.KeyReused e) {
        // 422: the same key came with a different payment. Doing it would hide a bug in the caller.
        return reply(HttpStatus.UNPROCESSABLE_CONTENT, "IDEMPOTENCY_KEY_REUSED", e);
    }

    // Runs when any controller lets this error escape.
    @ExceptionHandler(LedgerErrors.UnsupportedType.class)
    ResponseEntity<ApiError> unsupported(LedgerErrors.UnsupportedType e) {
        // 422: this endpoint does not offer that payment type.
        return reply(HttpStatus.UNPROCESSABLE_CONTENT, "UNSUPPORTED_PAYMENT_TYPE", e);
    }

    // Runs when any controller lets this error escape.
    @ExceptionHandler(LedgerErrors.RefundNotAllowed.class)
    ResponseEntity<ApiError> refundNotAllowed(LedgerErrors.RefundNotAllowed e) {
        // 422: the payment exists, but may not be refunded now.
        return reply(HttpStatus.UNPROCESSABLE_CONTENT, "REFUND_NOT_ALLOWED", e);
    }

    // Runs when any controller lets this error escape.
    @ExceptionHandler(LedgerErrors.UnknownPayment.class)
    ResponseEntity<ApiError> unknownPayment(LedgerErrors.UnknownPayment e) {
        // 404 = there is nothing at this address.
        return reply(HttpStatus.NOT_FOUND, "UNKNOWN_PAYMENT", e);
    }

    @ExceptionHandler(LedgerErrors.Conflict.class) // Phase 5: settlement or adjustment clashes with history.
    ResponseEntity<ApiError> conflict(LedgerErrors.Conflict e) {
        // 409 = it clashes with something already saved.
        return reply(HttpStatus.CONFLICT, "CONFLICT", e);
    }

    // Runs when any controller lets this error escape.
    @ExceptionHandler(LedgerErrors.TryLater.class)
    ResponseEntity<ApiError> tryLater(LedgerErrors.TryLater e) {
        // 503 = we cannot do it right now, but the same request may work soon.
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                .header("Retry-After", "2") // CHANGE ME: seconds before the caller (the switch) tries again.
                // The body says TRY_LATER, so a program can tell this apart from a real failure.
                .body(new ApiError("TRY_LATER", e.getMessage()));
    }

    // Runs when any controller lets this error escape.
    @ExceptionHandler(LedgerErrors.KeyInProgress.class)
    ResponseEntity<ApiError> inProgress(LedgerErrors.KeyInProgress e) {
        // 409: the first request with this key is still running.
        return ResponseEntity.status(HttpStatus.CONFLICT)
                .header("Retry-After", "1") // CHANGE ME: seconds the caller should wait before retrying.
                // A different code from KEY_REUSED on purpose: here waiting and retrying is the right thing to do.
                .body(new ApiError("IDEMPOTENCY_KEY_IN_PROGRESS", e.getMessage()));
    }
}
