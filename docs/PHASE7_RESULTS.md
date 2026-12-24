# Phase 7 Results: the bronze lakehouse (Spark + Iceberg)

**Date:** Dec 10, 2026. **Decision:** [0009](decisions/0009-bronze-lakehouse.md).

**Goal (IMPLEMENTATION_PLAN):** Spark Structured Streaming copies Kafka into an Iceberg bronze table using catch-up runs, with a dead-letter place for bad records. **Test:** kill Spark mid-batch and restart. **Done when:** every Kafka event is in bronze after recovery.

## 1. What was built

| Piece | File | What it does |
|---|---|---|
| Bronze job | `src/hawk/lake/bronze_job.py` | Spark 4.1 Structured Streaming, `Trigger.AvailableNow`: reads both ledger topics from its checkpoint, writes every message to `hawk.bronze.events`, copies bad ones to `hawk.bronze.dlq`, exits. Each commit is tagged `hawk.ingest-batch = <query id>:<batch id>`, so a replayed batch is never written twice. |
| Spark validator | same file | Spark SQL with the VARIANT type. Reasons: `NOT_JSON`, `NOT_OBJECT`, `WRONG_TYPE`, `MISSING:<f>`, `BAD:<f>`. |
| Judge's validator | `src/hawk/prove/contract.py` | The same rules in plain Python, written separately. |
| Shared cases | `tests/lake/contract_cases.json` | 41 messages (5 good, 36 poison incl. bad UTF-8, NaN, duplicate keys, 1e2, a number too big for 64 bits). Both validators must agree on all of them. |
| Iceberg reader | `src/hawk/prove/lakeread.py` | Reads Iceberg without Spark: catalog → metadata → manifest list → manifests → Parquet. |
| Runner + CLI | `src/hawk/lake/runner.py`, `__main__.py` | `hawk lake bronze / selftest / show`; start, pause, kill and wipe helpers for the chaos tests. |
| Compose service | `compose.yaml` `spark-lake` | Throwaway Spark container (profile `lake`), 1.8 GB cap. |
| New checks | `src/hawk/prove/checks.py` | **P19** every Kafka message in bronze exactly once, byte for byte. **P20** every poison message in the DLQ with the judge's reason, no good one there. |
| New chaos | `src/hawk/chaos/scenarios.py` | `kill_spark_mid_batch` (SIGKILL at 3 points in one batch) and `poison_event` (all 36 poison cases, then good traffic). Break the Bank runs a bronze catch-up before every prove. |

## 2. Done-when: measured on the real stack

**Contract agreement.** `hawk lake selftest`: Spark's validator gave the same verdict as the judge's on **41/41** cases, at the first try. `pytest tests/lake tests/prove`: **92 passed**.

**First catch-up.** 12,871 existing messages copied in 7 micro-batches of about 2,000, 0 poison, in 198 s. A catch-up with nothing new takes about 60 s (all start-up).

**Kill Spark mid-batch** (`kill_spark_mid_batch`, trial run). Each kill came after a backlog of 2 poison + 40 payments (122 messages, one batch). Before every kill the test checked the moment was real: `offsets/N` written, `commits/N` not, and the table's current snapshot tag present or absent as expected.

| Killed at | Batch | Bronze already had it? | DLQ already had it? | Restart wrote bronze | Restart wrote DLQ | prove |
|---|---:|---|---|---|---|---|
| before bronze | 8 | no | no | yes (once) | yes (once) | PROVED 20/20 |
| after bronze | 9 | yes | no | **skipped** (tag found) | yes (once) | PROVED 20/20 |
| after DLQ | 10 | yes | yes | **skipped** | **skipped** | PROVED 20/20 |

**Poison** (`poison_event`, trial run). All 36 bad cases from the shared file sent to Kafka (7 NOT_JSON, 4 NOT_OBJECT, 5 WRONG_TYPE, 4 MISSING, 16 BAD), then 5 good payments. All 36 in bronze with `valid = false` and in the DLQ with the exact expected reason; the good events behind them landed in the same run (nothing stuck). prove PROVED 20/20.

**The judge can fail (real lake, real Spark).** Each attack was made with Spark SQL on the live tables, judged, then undone with `CALL hawk.system.rollback_to_snapshot`:

| Attack | P19 | P20 | prove |
|---|---|---|---|
| none (clean) | PASS | PASS | exit 0 |
| DELETE one valid bronze row | **FAIL, 1 bad** | PASS | exit 1 |
| INSERT a copy of one bronze row | **FAIL, 1 bad** | PASS | exit 1 |
| DELETE one DLQ row | PASS | **FAIL, 1 bad** | exit 1 |
| after the three rollbacks | PASS | PASS | exit 0 |

**RAM.** The Spark container peaked at **1.09 GB** during a catch-up (cap 1.8 GB). It exists only while a catch-up runs.

**Full Break the Bank from a wipe (run 2, Dec 10, 2026): PASSED in 29.2 minutes.** All 11 scenarios passed their own checks, and `hawk prove` (with a bronze catch-up first) **PROVED 20/20 after every one**. The final picture: 10,415 Kafka messages, all in bronze; 42 poison (36 from `poison_event`, 6 from the Spark kills), all in the DLQ. Report: `data/chaos/break-the-bank-20261210-150101.json`.

| Scenario | own checks | prove | seconds |
|---|---|---|---:|
| judge_can_fail | PASS | 20/20 | 13 |
| same_payment_100_times | PASS | 20/20 | 3 |
| opposite_transfers | PASS | 20/20 | 12 |
| switch_timeout_after_money | PASS | 20/20 | 46 |
| kill_ledger_mid_payment | PASS | 20/20 | 42 |
| kill_debezium_and_kafka | PASS | 20/20 | 84 |
| consumer_dupes_and_reorder | PASS | 20/20 | 57 |
| settlement_faults | PASS | 20/20 | 40 |
| settlement_file_attacks | PASS | 20/20 | 28 |
| **kill_spark_mid_batch** | PASS (bronze skips 0/1/1, DLQ skips 0/0/1, as expected) | 20/20 | 406 |
| **poison_event** | PASS (36/36 in the DLQ with the right reason) | 20/20 | 83 |

Only "add a schema field" is NOT BUILT (Phase 8).

## 3. Failures met and fixed

1. **The first catch-up was slow (198 s for 12,871 messages).** Each batch was counted twice (two Spark actions, each re-reading Kafka and re-classifying). Fixed by caching the batch and getting both counts from one aggregation; the Spark web UI was also turned off. The remaining time is mostly Spark start-up, which is accepted (section 4).
2. **The Phase 6 database test failed** (`test_the_seeded_bank_passes`) once P19 and P20 existed: its hand-built snapshot had no Kafka messages and no lake, so both checks said SKIP, and that test demands PASS. Fixed by giving it an empty lake that matches an empty Kafka read. P19 and P20 themselves are tested by 9 new corruptions in `test_checks.py`.
3. **The first tamper run attacked nothing.** Git Bash rewrote the container path `/lake/tamper.py` into a Windows path, Spark failed to start, and prove of course passed. Caught because the script prints `TAMPER_DONE` with row counts and that line was missing. Fixed with `MSYS_NO_PATHCONV=1`. Same lesson as Phase 3 and Phase 6: **check that the attack really happened.**
4. **`uv run` could not replace `hawk.exe` while a background run used it** (Windows file lock). Worked around by calling the venv's Python and `hawk.exe` directly while a run is going.
5. **Full run 1 failed one scenario because the laptop went to sleep.** Windows logged sleep at 13:12 and wake at 14:06 (Kernel-Power events 42/107 and 507), in the middle of `kill_ledger_mid_payment`. Its 240 s recovery deadline is wall-clock time, so it ran out while the machine slept: "recovery did not finish everything in time". prove right after it still PROVED 20/20, and the other 11 scenarios passed (run 1: 86.9 min, about 33 min of it awake). A result taken across a sleep proves nothing either way, so the full run was repeated (run 2). **Keep the laptop awake during `hawk chaos`.**

## 4. Known limits

- **Each Spark run costs about 60 s even with nothing to do** (about 14 s resolving packages, 25 s starting Spark, 7 s opening tables). Break the Bank now takes about 29 minutes (run 2: 29.2), not the 18-20 I estimated when you chose "before every prove". A long-running stream (as on AWS) would remove this.
- The judge's Iceberg reader refuses tables with delete files (merge-on-read). Bronze only appends, so it never has them; if a later phase deletes from bronze in merge-on-read mode, prove will exit 2 ("cannot read") rather than guess.
- Only two topics are copied (`entries`, `payments`). `hawk.risk.alerts.v1` joins when Phase 9 creates it.
- Validation covers the keywords the schemas use today (`type`, `const`, `enum`, `minimum`). A schema using any other keyword is refused by both validators until support is added (Phase 8, schema evolution).
- Single Kafka node, single Spark container: this shows the recovery logic, not cluster behaviour.

## 5. Your part

- Summary in your own words, a 60-second explain-back, and one rewrite without AI. `reject_reason()` in `contract.py` or `already_landed()` in `bronze_job.py` is a good size.
- Explain-back topics:
  - what `offsets/N` and `commits/N` in the checkpoint mean, and why a crash between them replays batch N;
  - why Iceberg needs our snapshot tag to stop a duplicate (no transaction across two tables);
  - why bronze keeps the poison too, instead of only the DLQ;
  - why there are two validators, and what the shared case file is for;
  - how prove reads Iceberg without Spark (the five layers of files);
  - why the kill test checks the checkpoint and the table *before* killing (**a test must check that its attack really happened**, as in Phase 6).
