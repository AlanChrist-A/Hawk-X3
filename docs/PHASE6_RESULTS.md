# Phase 6 Results: `hawk prove` and Break the Bank

**Date:** Dec 10, 2026 (built Dec 5, verified Dec 10). **Result: passed.**

| Check | How to run it | Result |
|---|---|---|
| Java tests | `cd ledger`, then `.\mvnw.cmd clean test` | 109 of 109 pass: 106 from before + 3 for the read-only `hawk_audit` login |
| prove's own tests | `uv run pytest tests/prove -q` | 38 of 38 pass: a correct hand-built bank passes, 26 hand-made corruptions each fail the right check, and 5 corruptions of a real database are first refused by the guards, then forced through and caught |
| Break the Bank | `uv run hawk chaos` (wipes the local stack first, about 9 minutes) | **PASSED**: 9 of 9 scenarios, and `hawk prove` proved 18 of 18 checks after every one |

Decision and study notes: [0008](decisions/0008-hawk-prove-and-break-the-bank.md).

## 1. What was built

| Part | File | What it does |
|---|---|---|
| Read-only judge login | [`V7__audit_login.sql`](../ledger/src/main/resources/db/migration/V7__audit_login.sql), [`AuditLoginTest.java`](../ledger/src/test/java/com/hawkx3/ledger/db/AuditLoginTest.java) | `hawk_audit` can read every table and write none. The test checks this for every table that exists. |
| Snapshot | [`src/hawk/prove/snapshot.py`](../src/hawk/prove/snapshot.py) | Plain records for everything prove looks at |
| Sources | [`src/hawk/prove/sources.py`](../src/hawk/prove/sources.py) | Reads Postgres in one `REPEATABLE READ, READ ONLY` transaction, then the switch's truth, then Kafka |
| 18 checks | [`src/hawk/prove/checks.py`](../src/hawk/prove/checks.py) | Pure functions P01-P18 covering H1-H11. H12 waits for Phase 8. |
| `hawk prove` | [`src/hawk/prove/__main__.py`](../src/hawk/prove/__main__.py) | Exit 0 = proved, 1 = a check failed, 2 = a source could not be read. Saves `data/prove/prove-<time>.json`. |
| `hawk chaos` | [`src/hawk/chaos/`](../src/hawk/chaos/) | Wipes and rebuilds the stack, runs every scenario, runs prove after each one |
| Launcher | [`src/hawk/cli.py`](../src/hawk/cli.py) | `uv run hawk prove`, `uv run hawk chaos`, `uv run hawk recon` |

## 2. Done-when: measured on the real stack (run 6, Dec 10, 2026)

**"One command runs all chaos scenarios and exits with an error if any paisa disagrees."** `uv run hawk chaos` exited 0 after 8.5 minutes. Report: `data/chaos/break-the-bank-20261210-113639.json`.

| Scenario | What happened | Own checks | prove |
|---|---|---|---|
| baseline | The empty bank, straight after the wipe | - | 18/18 |
| `judge_can_fail` | prove's 38 tests, including the real-database corruptions | 38 passed | 18/18 |
| `same_payment_100_times` | 100 requests with one key, released at the same instant | 1 payment, 1 payment id | 18/18 |
| `opposite_transfers` | 240 payments between the same accounts in both directions, 16 threads | 0 deadlocks, 240 POSTED, 11.6 s | 18/18 |
| `switch_timeout_after_money` | The network moved the money 20 times and lost the reply | 20 answered PENDING, all 20 finished by recovery as POSTED | 18/18 |
| `kill_ledger_mid_payment` | 200 outward + 20 inward on a chaotic network; the ledger JVM really hard-killed and restarted | 2 ledger starts, 55 payments finished by recovery | 18/18 |
| `kill_debezium_and_kafka` | Connect and Kafka each hard-killed during traffic | 1,869 payments answered: 246 while Debezium was down, 829 while Kafka was down; every event reached Kafka afterwards | 18/18 |
| `consumer_dupes_and_reorder` | 8,160 real events fed to the verifier with 741 repeats, 603 swapped neighbours and 1 lost event | 741 of 741 repeats recognised, 602 temporary gaps healed, exactly 1 real gap reported | 18/18 |
| `settlement_faults` | 3 settlement cycles with 32 injected faults | 4 of 4 found for each of the 8 break types, 0 false alarms | 18/18 |
| `settlement_file_attacks` | A file imported twice, one byte changed, cut short, a second file for a settled cycle, and a cycle's file arriving late; then one write-off, sent twice | All 4 bad files refused with the right reason; 67 late payments tracked as TIMING then cleared; the write-off posted once (DR 5100 / CR 1900), the retry said "already posted" | 18/18 |

The whole bank after every attack: 56 accounts, 2,725 payments, 2,864 journals, 5,735 entries, 8,980 outbox events, 619 network rows, 5 settled cycles, 99 breaks. Every one of the 18 checks passed.

**"A corrupted test database must make prove fail."** Proved by `judge_can_fail`, which runs on every chaos run:

| Corruption on a real database | The guard | prove |
|---|---|---|
| An entry's amount changed | refused (H2: entries are append-only) | P01 fails: journal not balanced |
| A stored balance changed | refused | P03 fails: balance does not match the entries |
| An outbox event deleted | refused | P12 fails: a journal has no event |
| A payment's history row deleted | refused | P08 fails: illegal history chain |
| An entry deleted | refused | P01 fails |

Each corruption is first refused by the database's own guard. Then the guards are switched off (`session_replication_role = replica`, superuser only), the change goes through, and prove fails on it.

## 3. Failures met and fixed

The first five full runs failed. Every failure was in the test machinery, not in the bank, but two of them meant earlier results had proved less than they claimed.

1. **The ledger "hard kill" never killed the ledger (also affects Phase 3).** On this laptop, `java` on PATH is Oracle's `javapath\java.exe` launcher. It starts the real JVM (`D:\JDK\bin\java.exe`) as a separate child process. Killing the launcher left the real ledger running. The restart then failed with "Port 8080 was already in use", but the readiness check got an answer from the *old* ledger and reported "up". The runner in [`kill_test.py`](../src/hawk/phase3/kill_test.py) now:
   - kills the whole process tree (`taskkill /F /T`),
   - fails if the API still answers after the kill,
   - refuses to start if a ledger is already answering,
   - says "up" only while its own process is alive.

   Python's venv launcher was tested the same way: its child dies with it, so the Phase 0 and Phase 4 kills were real.
2. **Kafka needs about 30 s after a hard kill.** Its old registration has to expire first (the log shows `DUPLICATE_BROKER_REGISTRATION`). The scenario read Kafka at once and crashed. It now waits until Kafka answers, and its catch-up loop treats "not reachable yet" as "keep waiting" within its 300 s limit.
3. **A restarted Connect took 167 s, and the scenario silently skipped the Kafka kill.** Connect scanned every plugin jar on start. The healer gave up after 180 s and raised an error inside the chaos thread, which swallowed it, so Kafka was never killed. Fixes:
   - `CONNECT_PLUGIN_DISCOVERY: service_load` in `compose.yaml` (startup went from 167 s to 16 s);
   - an error in the chaos thread now fails the scenario;
   - the scenario also fails unless both Connect and Kafka really were killed.
4. **On a freshly wiped volume, the switch crashed during Postgres's first-boot restart.** `pg_isready` asked over the local socket, where Postgres's temporary init server already looks "ready". The health check now asks over TCP (`-h 127.0.0.1`), which only the real server answers, and the switch has `restart: on-failure` as a second guard.
5. Smaller ones: the wipe deletes only the `pgdata` and `kafkadata` volumes (`down -v` would also have deleted Spark's downloaded jars); the consumer scenario now removes Kafka's own repeats before adding its own; a write-off helper was written for both directions because Phase 5's demo only handled outward lines.

## 4. Known limits

- prove judges what it can see. A bug that writes wrong but consistent data everywhere would still pass (see 0008, "Honest limits").
- In run 6 the random swaps touched only entry events, not payment events (`payment_swaps: 0`), so "every backwards payment is flagged" passed with nothing to flag. The tiny-bank tests cover that path; a future run with another seed may exercise it on the real stack.
- The scenarios are a fixed list with fixed seeds. They do not search for new combinations of failures.
- Not built yet, and shown as NOT BUILT in every report: kill Spark mid-batch and a poison event (Phase 7), a new schema field and H12 gold totals (Phase 8).
- The internal and admin endpoints still have no authentication. Keep them on localhost.

## 5. Your part

- Summary in your own words, a 60-second explain-back, and one rewrite without AI. `p01_journals_balanced` or `p07_rrn_posted_once` in `checks.py` is a good size.
- Explain-back topics:
  - why the judge must not be able to write;
  - why prove re-derives "matched" instead of calling `classify()`;
  - why one `REPEATABLE READ` snapshot, and why Kafka is read *after* Postgres;
  - why SKIP is never a pass;
  - how the guards and the judge are two layers;
  - what the "java launcher" bug teaches: **a test must check that its attack really happened.**
