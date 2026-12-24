# Phase 3 Results: UPI switch, outward, inward and recovery

**Date:** Dec 3, 2026. **Result: passed.** All 91 Java tests pass (`cd ledger`, then `.\mvnw.cmd clean test`; Docker Desktop must be running). The 8 switch tests pass (`uv run pytest tests/switch -q`), and so does the real-kill test.

> **Correction (Dec 10, 2026, found in Phase 6):** The Dec 3 real-kill run below never killed the ledger.
>
> - On Windows, `java` is a small launcher (Oracle's `javapath`) that starts the real JVM as a child process. `proc.kill()` killed only the launcher, so the old JVM kept serving the API.
> - The restarted ledger then failed with "Port 8080 was already in use". You can see this in `data/phase3/ledger-run2.log`.
> - So the "kill" row in section 2 measured a ledger that was never down. Treat that row as invalid.
>
> **What changed in the runner (`kill_test.py`):**
> - It now kills the whole process tree (`taskkill /F /T`).
> - It waits until the API really stops answering. If a child process survives, the run fails.
> - `start()` refuses to run if a ledger is already answering.
>
> **Re-run on Dec 10 with the fixed runner: passed.**
> - Two real starts. Each one was a new process ID and was confirmed down before the restart.
> - 330 of 330 network payments agree with the switch's truth: 243 outward posted, 57 outward reversed, 30 inward posted.
> - 0 problems. Debits = credits.
> - Recovery finished 247 payments in total, and 86 of them were reversed after a VOID.
> - A whole-bank `hawk prove` afterwards passed all 18 checks.
>
> **One more change:** the kill test now judges only its own run's accounts and RRNs. The whole bank is judged by `hawk prove` (check P15). Without this change, the Phase 6 chaos run's deliberately injected settlement faults made it report 12 false disagreements.

## 1. What was built

| Part | File | What it does |
|---|---|---|
| UPI Switch Simulator | [`src/hawk/switch/`](../src/hawk/switch/) | FastAPI service with pay, status, VOID, inward, refund, fault injection and truth. Its truth lives in its own `switch_sim` database. |
| Migration | [`V4__network_payments.sql`](../ledger/src/main/resources/db/migration/V4__network_payments.sql) | Adds counterparty and recovery attempts, shape rules for each payment type, and H8 now also freezes the counterparty |
| Outward | [`OutwardPaymentService.java`](../ledger/src/main/java/com/hawkx3/ledger/service/OutwardPaymentService.java) | TX1 debit and `PENDING`, then the switch call with no transaction open, then TX2 post or reverse |
| Inward | [`InwardService.java`](../ledger/src/main/java/com/hawkx3/ledger/service/InwardService.java) | Credits arriving money once per RRN (H5), including refunds of outward payments |
| Recovery | [`RecoveryWorker.java`](../ledger/src/main/java/com/hawkx3/ledger/service/RecoveryWorker.java), [`RecoveryDecision.java`](../ledger/src/main/java/com/hawkx3/ledger/core/RecoveryDecision.java) | Claims work with SKIP LOCKED and a backoff lease, then makes a status check, VOID when needed, and posts or reverses |
| On-us refund | `PaymentService.refund` | Writes a new `ON_US_REFUND` journal and moves the payment `POSTED → REFUNDED` |
| Crash hooks | [`CrashPoints.java`](../ledger/src/main/java/com/hawkx3/ledger/service/CrashPoints.java) | 8 named crash points, usable only in tests |
| Real kill | [`src/hawk/phase3/kill_test.py`](../src/hawk/phase3/kill_test.py) | Hard-kills the real ledger process during traffic, restarts it, then checks everything |

## 2. Done-when checks (measured)

| Check | Result |
|---|---|
| A crash at every crash-map point (CrashMapTest) | **11 of 11 recover.** After each one, Hawk's state matches the switch's truth and the balance equals what the truth says. |
| Network faults: decline, lost reply, lost request, late arrival before and after VOID, switch down | **9 of 9 pass.** A payment with no answer stays `PENDING` and is never guessed. |
| 4 recovery workers at once on 20 `PENDING` payments | Each payment was finished **exactly once**: 10 posted and 10 reversed. |
| The same inward RRN delivered 20 times at once | **Credited once** |
| **Real kill:** 300 outward payments (switch in CHAOS mode) plus 30 inward, with a hard kill of the ledger after 100 answers, a 4-second outage and a restart | **Passed.** 330 of 330 network payments agree with the switch's truth: 243 outward posted, 57 outward reversed, 30 inward posted. 0 left `PENDING`. Every key made one payment. Each account's balance equals the truth to the paisa, and debits = credits. Recovery finished 83 payments, 31 of them reversed after a VOID. |

**One failure reproduced, to show the tests have teeth:** I changed recovery to treat `NOT_FOUND` as a failure and reverse at once. 3 tests failed. The worst case was `expected "VOIDED" but was "SUCCESS"`: the late payment landed at the switch after Hawk had already given the customer the money back, so the bank paid twice. With the real code back, all tests pass.

## 3. Failures met and fixed

1. **The test app listened on 8080, not the fixed test port.** The web server starts before ordinary beans are created, so a port set there arrived too late. I fixed it with an `ApplicationContextInitializer` (`PortInitializer`).
2. **`syntax error at or near "="`:** Java text blocks drop trailing spaces, so `WHERE ` + `rrn = ?` became `WHERErrn`. I kept the space with `\s`.
3. **An old Phase 2 test put an RRN on an on-us payment.** The new V4 rule correctly refuses that, so I updated the test.
4. **Compose Postgres already had a volume**, so `03-switch-db.sql` never ran on its own. I ran it once by hand. In Git Bash this needs `MSYS_NO_PATHCONV=1`.

## 4. Known limits

- The internal and admin endpoints have no authentication. Keep them on localhost.
- The STUCK alert is only a log line.
- Settlement files come in Phase 5, and outbox events in Phase 4.
- The first test run builds the switch image, which takes about 4 minutes. After that, Docker's cache makes it fast.

## 5. Your part

- Summary in your own words, a 60-second explain-back, and one rewrite without AI. `RecoveryDecision.decide()` is a good size.
- Explain-back topics: why debit before calling the switch; why a timeout is not a failure; what VOID protects against; how SKIP LOCKED and `WHERE state = 'PENDING'` stop double finishing.
