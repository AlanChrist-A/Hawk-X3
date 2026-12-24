# Decision 0004: Idempotency, lock order and a least-privilege app login

**Date:** Dec 2, 2026. **Status:** accepted.

## Decision

1. **Idempotency:** `INSERT ... ON CONFLICT (key) DO NOTHING` decides one winner per `Idempotency-Key`. A SHA-256 hash of the request spots "same key, different body" (422). The exact response is saved as JSON and replayed with the header `Idempotent-Replayed: true`. Client errors (400/422 before any work) are not saved.
2. **One transaction per on-us payment:** the key claim, locks, checks, payment row, history row, journal and saved response all commit together.
3. **Lock order:** both balance rows are locked in ascending ID order by the database function `hawk_lock_accounts`, before anything is written.
4. **App login:** the app connects as `hawk_ledger`, which owns nothing. It has `SELECT`/`INSERT` and a few column-level `UPDATE` rights, and no `DELETE` or `TRUNCATE`. Flyway runs as the owner. Balance changes and row locking run through `SECURITY DEFINER` functions.
5. **H8 in the database:** a trigger allows only the state moves in ARCHITECTURE 5.4 and freezes a payment's type, amount and accounts.
6. **Failed payments are saved:** insufficient funds or a blocked sender creates a `FAILED` payment with a reason and no journal, so a retry gets the same answer.

## Why

- The unique key makes the database the referee. Two racing requests cannot both win, even across app servers.
- With a fixed lock order, two payments can wait on each other but never deadlock.
- Phase 1 found that a table owner can disable triggers. An app login that owns nothing cannot.
- Postgres needs `UPDATE` rights for `SELECT ... FOR UPDATE`. Granting that would let the app attempt balance updates, so locking moved into a function instead (found in the first test run).

## Options not chosen

- **Redis or in-memory idempotency:** lost on restart, and not in the same transaction as the money.
- **`SERIALIZABLE` isolation with retries:** correct, but harder to explain, and it needs retry loops. Explicit row locks are clearer here.
- **Granting `UPDATE (last_seq)` just so locking works:** the trigger would still block misuse, but it is a wider right than needed.

## Honest limits

- Opening deposits are simulated money from account 1000. Any client can request one in this version.
- Account status is read without a lock. A restriction landing during a payment takes effect on the next payment.
