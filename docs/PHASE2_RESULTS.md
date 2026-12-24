# Phase 2 Results: Safe on-us payments

**Date:** Dec 2, 2026. **Result: passed.** 55 of 55 tests pass with `cd ledger`, then `.\mvnw.cmd clean test` (Docker Desktop must be running). The separate 100,000-payment check also passed.

## 1. What was built

| Part | File | What it does |
|---|---|---|
| Migration | [`V3__payments_and_app_role.sql`](../ledger/src/main/resources/db/migration/V3__payments_and_app_role.sql) | Payments, state history and idempotency keys. Journals now link to payments. Adds the H8 state guard, the `hawk_lock_accounts` function and the `hawk_ledger` app login. |
| Service | [`PaymentService.java`](../ledger/src/main/java/com/hawkx3/ledger/service/PaymentService.java) | On-us payment in one transaction: claim key → lock in ID order → check → write → save response |
| Service | [`AccountService.java`](../ledger/src/main/java/com/hawkx3/ledger/service/AccountService.java) | Opens accounts (with an optional simulated deposit), balances and statements |
| SQL | [`repository/`](../ledger/src/main/java/com/hawkx3/ledger/repository/) | Plain SQL through `JdbcClient` |
| API | [`api/`](../ledger/src/main/java/com/hawkx3/ledger/api/) | `POST/GET /v1/accounts`, `GET /v1/accounts/{id}/statement`, `POST/GET /v1/payments`, plus error mapping |
| App database | [`db/init/02-ledger-db.sql`](../db/init/02-ledger-db.sql) | A separate `ledger` database in the compose Postgres |

## 2. Done-when checks (measured)

| Check | Result |
|---|---|
| Same payment fired 100 times at once (20 threads, one key) | **Posted once.** One journal; 99 replays of the same payment ID; sender charged once. |
| Opposite transfers in parallel (200 A→B and 200 B→A, 16 threads) | **0 deadlocks.** Final balances are exact. |
| jqwik: 60 random sequences of 1-25 payments vs an in-memory model | Every payment posted **if and only if** the model said there was enough money. Every balance matched, and the total was unchanged. |
| **100,000 payments**, 50 accounts, 8 threads | **98,374 posted and 1,626 failed cleanly** (insufficient funds). 0 errors and 0 deadlocks. Ledger debits = credits, every balance = sum of its entries, sequences 1..n with no gaps, total money unchanged, and POSTED payments = ON_US journals. Ran in **379.8 s ≈ 263 payments/s** on this laptop (Testcontainers Postgres, one machine, so this is not a production benchmark). |
| Real app against the compose Postgres | `spring-boot:run` → open 2 accounts → pay Rs 125.50 → retry with the same key: `201`, `Idempotent-Replayed: true`, same ID, balances 37,450 / 12,550 paise. All app connections showed as `hawk_ledger`. |

**Proof the deadlock test has teeth:** with ordered locking removed, the same test failed with Postgres `ERROR: deadlock detected`. With it restored, there are 0 deadlocks.

## 3. Rules now enforced (new in Phase 2)

| Rule | How |
|---|---|
| H4: one key = at most one payment | Primary key plus `ON CONFLICT DO NOTHING`. A different body gets 422, and a replay gets the saved response. |
| H5: one RRN at most once | `UNIQUE` on `payments.rrn`, used from Phase 3 |
| H8: only allowed state moves | Database trigger plus `PaymentState.java`. Type, amount and accounts can never change. |
| History kept | `payment_transitions` is append-only, and payments cannot be deleted |
| Least privilege | The app login `hawk_ledger` cannot `UPDATE`/`DELETE`/`TRUNCATE` history, change balances, disable triggers, set `session_replication_role` or create objects. All of this is tested. |

## 4. Failures met and fixed

1. **Docker Desktop was closed:** Testcontainers reported "Could not find a valid Docker environment". I restarted Docker.
2. **`permission denied for table account_balances`:** Postgres requires `UPDATE` rights to run `SELECT ... FOR UPDATE`. Rather than give the app update rights on balances, locking moved into the `SECURITY DEFINER` function `hawk_lock_accounts`. That also keeps the lock order inside the database. V3 was edited in place, because it had only ever run on throwaway test databases.

## 5. Known limits (later phases)

- Only `ON_US` works. `OUTWARD`/`INWARD` return 422 until Phase 3 (switch, recovery, reversals, refunds).
- There are no outbox events yet; those come in Phase 4.
- Opening deposits are simulated money, and any client can request one.
- Old idempotency keys are never cleaned up yet.

## 6. Still to do (your part)

- Summarise Phases 0-2 in your own words.
- Give a 60-second explain-back covering the idempotency key and why the database picks the winner, lock ordering and deadlocks, why `FAILED` payments are saved, and why the app has its own login.
- Rewrite one small piece without AI. `PaymentState.next()` or `requestHash()` is a good size.
