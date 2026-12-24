# Decision 0005: The UPI switch, recovery, and how crashes are tested

**Date:** Dec 3, 2026. **Status:** accepted. You chose these options on the Phase 3 question card.

## Decision

1. **The switch is a real, separate Python service** (`src/hawk/switch`, FastAPI). It keeps the network truth in its own `switch_sim` database, and the ledger login cannot even connect to that database. The Java tests build and run this same switch in a container, not a Java imitation.
2. **Outward payments use two transactions with a network call between them.** TX1 debits the sender into 2200 and saves `PENDING` with a fresh RRN. Then the switch is called with no transaction open. TX2 posts or reverses. With no answer, the payment stays `PENDING`.
3. **Recovery never guesses.** The decision table lives in one pure function (`core/RecoveryDecision.java`):

   | Switch says | Action |
   |---|---|
   | `SUCCESS` | Post |
   | `FAILED` or `VOIDED` | Reverse |
   | `NOT_FOUND` inside the safe window | Wait |
   | `NOT_FOUND` after the window | VOID, then decide from the VOID answer |
   | No answer | Wait |

4. **Claiming work:** `FOR UPDATE SKIP LOCKED` plus a backoff lease on `next_check_at`. Finishing a payment is a compare-and-set (`WHERE state = 'PENDING'`), so the live request and recovery can never both finish it.
5. **Idempotent replay returns the current state.** A retry of a `PENDING` outward payment shows `POSTED` or `REVERSED` once that is known. The HTTP code follows the state:

   | State | HTTP code |
   |---|---|
   | `PENDING` | 202 |
   | `REVERSED` | 200 |
   | Anything else | 201 |

6. **Refunds:** an on-us refund adds a new `ON_US_REFUND` journal on the same payment. An outward payment is refunded by the other bank, so it arrives as a new inward payment with its own RRN, linked to the original, and the original moves to `REFUNDED`. An inward refund for an original that is still `PENDING` gets `503 TRY_LATER`, so the switch delivers it again later.
7. **Crash testing:** named crash points (`CrashPoints.java`) throw at each crash-map point in tests. These hooks are switched off in the real app. On top of that, one real hard kill of the ledger process runs during traffic (`src/hawk/phase3/kill_test.py`).

## Why

- A switch inside the ledger could be read directly, so the ledger could "cheat". A Java fake used in tests could drift away from the real switch.
- A timeout is not a failure. Reversing on "not found" refunds the customer while a late copy of the payment may still land. That creates money, and the planted-bug test in PHASE3_RESULTS shows exactly this. VOID makes "never arrived" permanent before we reverse.
- Holding a transaction during a network call would let one slow switch freeze customers' accounts.
- A stale `PENDING` replay forces every caller to poll. Returning the current state gives the same safety (no second payment) with a more useful answer.
- Hooks cover every crash point quickly and repeatably. The real kill shows the same guarantees hold when the operating system kills the process.

## Options not chosen

- **Reverse at once on timeout or `NOT_FOUND`:** simple, but wrong (see above).
- **Hold the account lock while calling the switch:** correct for one payment, but it blocks the bank.
- **A real kill at every point:** slower and hard to repeat. One real kill plus a hook at every point covers both needs.
- **Refunding outward payments through our own endpoint:** we cannot pull money back from another bank. Only that bank can send it.

## Honest limits

- `/internal/switch/inward` and the switch's admin endpoints have no authentication (no mTLS or signatures). Keep them on localhost.
- The STUCK alert is only a log line. Metrics and alerting come later (Phase 13).
- The switch makes one database connection per request. That is fine for tests, not for high load.
- Settlement files (`/sim/settlement/close`) come in Phase 5.
