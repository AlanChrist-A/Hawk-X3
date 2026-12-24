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

@RestControllerAdvice
public class ApiErrorHandler {

    /** The JSON error body. */
    public record ApiError(String error, String message) {}

    private static ResponseEntity<ApiError> reply(HttpStatus status, String code, Exception e) {
        return ResponseEntity.status(status).body(new ApiError(code, e.getMessage()));
    }

    @ExceptionHandler(IllegalArgumentException.class)
    ResponseEntity<ApiError> badInput(IllegalArgumentException e) {
        return reply(HttpStatus.BAD_REQUEST, "BAD_REQUEST", e);
    }

    @ExceptionHandler(LedgerErrors.UnknownAccount.class)
    ResponseEntity<ApiError> unknownAccount(LedgerErrors.UnknownAccount e) {
        return reply(HttpStatus.UNPROCESSABLE_CONTENT, "UNKNOWN_ACCOUNT", e);
    }

    @ExceptionHandler(LedgerErrors.KeyReused.class)
    ResponseEntity<ApiError> keyReused(LedgerErrors.KeyReused e) {
        return reply(HttpStatus.UNPROCESSABLE_CONTENT, "IDEMPOTENCY_KEY_REUSED", e);
    }

    @ExceptionHandler(LedgerErrors.UnsupportedType.class)
    ResponseEntity<ApiError> unsupported(LedgerErrors.UnsupportedType e) {
        return reply(HttpStatus.UNPROCESSABLE_CONTENT, "UNSUPPORTED_PAYMENT_TYPE", e);
    }

    @ExceptionHandler(LedgerErrors.RefundNotAllowed.class)
    ResponseEntity<ApiError> refundNotAllowed(LedgerErrors.RefundNotAllowed e) {
        return reply(HttpStatus.UNPROCESSABLE_CONTENT, "REFUND_NOT_ALLOWED", e);
    }

    @ExceptionHandler(LedgerErrors.UnknownPayment.class)
    ResponseEntity<ApiError> unknownPayment(LedgerErrors.UnknownPayment e) {
        return reply(HttpStatus.NOT_FOUND, "UNKNOWN_PAYMENT", e);
    }

    @ExceptionHandler(LedgerErrors.Conflict.class) // Phase 5: settlement or adjustment clashes with history.
    ResponseEntity<ApiError> conflict(LedgerErrors.Conflict e) {
        return reply(HttpStatus.CONFLICT, "CONFLICT", e);
    }

    @ExceptionHandler(LedgerErrors.TryLater.class)
    ResponseEntity<ApiError> tryLater(LedgerErrors.TryLater e) {
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                .header("Retry-After", "2") // CHANGE ME: seconds before the caller (the switch) tries again.
                .body(new ApiError("TRY_LATER", e.getMessage()));
    }

    @ExceptionHandler(LedgerErrors.KeyInProgress.class)
    ResponseEntity<ApiError> inProgress(LedgerErrors.KeyInProgress e) {
        return ResponseEntity.status(HttpStatus.CONFLICT)
                .header("Retry-After", "1") // CHANGE ME: seconds the caller should wait before retrying.
                .body(new ApiError("IDEMPOTENCY_KEY_IN_PROGRESS", e.getMessage()));
    }
}
