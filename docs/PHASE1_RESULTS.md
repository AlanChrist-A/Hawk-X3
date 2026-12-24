# Phase 1 Results: Money core and database guards

**Date:** Dec 2, 2026. **Result: passed.** 30 of 30 tests pass on a clean build: `cd ledger`, then `.\mvnw.cmd clean test` (Docker Desktop must be running).

## 1. What was built

| Part | File | What it does |
|---|---|---|
| Project | [`ledger/pom.xml`](../ledger/pom.xml) | Spring Boot 4.2.0, Java 25, Flyway, Testcontainers, built with the Maven Wrapper (Maven 3.10.2) |
| `Money` | [`core/Money.java`](../ledger/src/main/java/com/hawkx3/ledger/core/Money.java) | Whole paise, always above zero, and fails loudly on overflow |
| `PaymentState` | [`core/PaymentState.java`](../ledger/src/main/java/com/hawkx3/ledger/core/PaymentState.java) | The state machine from ARCHITECTURE 5.4. Final states can never move. |
| `JournalRecipe` | [`core/JournalRecipe.java`](../ledger/src/main/java/com/hawkx3/ledger/core/JournalRecipe.java) | All 8 recipes from ARCHITECTURE 4.3, settlement included. Each one is balance-checked when it is built. |
| Tables | [`V1__ledger_core.sql`](../ledger/src/main/resources/db/migration/V1__ledger_core.sql) | Accounts, balances, journals, entries, and the 4 system accounts |
| Guards | [`V2__ledger_guards.sql`](../ledger/src/main/resources/db/migration/V2__ledger_guards.sql) | Triggers for H1, H2, H3, H6 and H7 |

## 2. How each rule is enforced in Postgres

| Rule | Guard | Test that attacks it with direct SQL |
|---|---|---|
| H1: debits = credits | Deferred constraint trigger, checked at `COMMIT`. Empty journals are refused too. | Unbalanced, one-sided and empty journals are all refused. Nothing is left behind. |
| H2: append-only | `BEFORE UPDATE/DELETE` row triggers plus `BEFORE TRUNCATE` statement triggers | `UPDATE`, `DELETE` and `TRUNCATE` on entries and journals are all refused |
| H3: above zero | `CHECK (amount_paise > 0)` plus a clear message in the entry trigger | Transfers of 0 and -500 paise are refused |
| H6: no overdraft | `CHECK (balance_paise >= 0)`, hit by the balance update | Sending Rs 100.01 from Rs 100 is refused. Sending exactly Rs 100 works. |
| H7: balance = sum of entries | Balances change only through the entry trigger. Direct `UPDATE`, `DELETE` or a non-zero new row is refused. Forged `account_seq` and `balance_after` values are overwritten. | 300 random transfers (seed 7): every balance equals credits minus debits, sequences run 1..n with no gaps, the total stays Rs 5,000, and ledger debits = credits |

**Proof the tests have teeth:** with `V2__ledger_guards.sql` removed and a clean build, **all 14 database tests fail**. With it, they all pass.

## 3. Failures met and fixed

1. **Spring Boot version name:** start.spring.io calls it `4.2.0.RELEASE`, but Maven Central publishes it as `4.2.0`. Fixed in `pom.xml`.
2. **Time zone:** Windows reports India's time zone by its old name `Asia/Calcutta`, and Postgres 16.16 refused the connection (`invalid value for parameter "TimeZone"`). The ledger now runs in UTC, set in two places: `argLine` in `pom.xml` and `main()`. UTC is the normal choice for money systems anyway.
3. **A false pass:** the first "remove the guards" check still passed, because Maven had kept an old copy of V2 in `target/`. Running `clean` fixed it. **Lesson:** a test that has never failed has not been proven.

## 4. Known limits (to fix in later phases)

- A table owner or superuser can still disable triggers. **Phase 2** adds a least-privilege app role that owns no tables and has no `UPDATE`/`DELETE` rights.
- A new balanced pair can still be added to an old journal. Phase 2 should write only whole journals.
- `journals.payment_id` has no foreign key yet. It gets one when the `payments` table is added in Phase 2.
- The app is not run against the compose Postgres yet. Phase 2 decides that database and adds the API.

## 5. Still to do (your part)

- Write in your own words what Phase 1 guarantees.
- Give a 60-second explain-back covering double-entry, debit vs credit for a liability, deferred trigger, append-only, and why the guards live in the database and not only in Java.
- Rewrite one small piece without AI, for example `Money.java` or `PaymentState.next()` (the learning rule).
