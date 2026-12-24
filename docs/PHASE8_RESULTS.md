# Phase 8 Results: silver, gold, data quality and schema evolution

**Date:** Dec 10, 2026. **Decision:** [0010](decisions/0010-silver-gold-and-schema-evolution.md).

**Final verdict (Dec 23, 2026): PASSED.** A full Break the Bank from a wipe: **12 of 12 scenarios, `hawk prove` 22/22 after every one**, 54.9 minutes. Report: `data/chaos/break-the-bank-20261223-021313.json`. Details in [section 6](#6-the-final-full-run-dec-23-2026). Repeated that evening on the updated Postgres and switch images: 12 of 12 again, 52.1 minutes (`data/chaos/break-the-bank-20261223-185315.json`). The sections before it are the record from Dec 10, when 11 of 12 passed.

**Goal (IMPLEMENTATION_PLAN):** silver and gold tables, quality checks, snapshot ids in proof reports, and H12 in `hawk prove`.
**Tests:** replay the same batch, add late events, change a schema field.
**Done when:** gold totals exactly match the ledger after a mid-stream restart.

## 1. What was built

| Piece | File | What it does |
|---|---|---|
| Silver + gold job | `src/hawk/lake/silver_gold.py` | Runs in the same Spark run as bronze. Reads bronze with Iceberg's streaming source (own checkpoint `checkpoints/silver`). `MERGE` new events into `silver.entries` / `silver.payment_events` by `event_id`, recomputes `silver.payments` from each payment's whole history, then rebuilds the touched India business days of the three gold tables. |
| Quality checks | same file, `quality()` | 13 checks after every run (Q01-Q13), saved in `hawk.quality.checks`. `hawk lake run` exits 1 if one fails. |
| Spark self-test | same file, `selftest()` | Scratch tables: a replay, a resend, poison, out-of-order and late events, a late creation event, a new column. |
| Schema change | `ledger/.../V8__event_currency.sql`, `schemas/events/*.json` | Every new event carries the optional `"currency": "INR"`. |
| Compatibility test | `tests/lake/test_schema_compat.py` | Each contract compared with its frozen first version: nothing removed, changed or newly required. |
| Judge | `src/hawk/prove/checks.py`, `lakeread.py`, `sources.py` | **P21** silver = ledger, field for field. **P22 (H12)** gold totals = ledger totals, to the paisa. Silver and gold are read without Spark, by Iceberg field id. |
| Time travel | `hawk lake timetravel <report>` | Re-reads silver and gold at the exact snapshot ids a proof saved, and compares with that proof's gold totals. |
| Chaos | `src/hawk/chaos/scenarios.py` | `kill_spark_mid_batch` gains 2 kill points (after silver entries, half-way through gold). New `add_schema_field`: Flyway V8 rolled out to the running bank. |

`hawk prove` now has **22 checks** and nothing "not built": H1-H12 are all checked. Break the Bank has **12 scenarios** and nothing "not built".

## 2. Done-when: measured on the real stack

**Tests.**

| Test | Result |
|---|---|
| `hawk lake selftest` | validators agree on **46/46** cases; silver self-test **18/18** checks |
| `pytest tests/lake tests/prove` | **168 passed** |
| prove's corruption tests | **46** corruptions, each caught by the right check |
| Java tests | **109/110** in the full run; the 1 failure (`LedgerApiTest`, timing under load) passed when rerun (section 3). Includes the new `eventsCarryCurrencySinceV8`. |

**First real lake run** on the Phase 7 bank: 10,415 Kafka messages, 6,453 entries, 3,596 payment events.
- All 13 quality checks passed.
- `hawk prove` then **PROVED 22/22**.
- `hawk lake timetravel` on that report: **TIME TRAVEL OK**. The old snapshots gave exactly the measured totals (debits = credits = 82,226,141 paise, 3,223 journals, 3,076 payments).

**Replay after a mid-stream restart** (`kill_spark_mid_batch`, trial run; the full run below repeated it with the same result). Each kill came after a backlog of 2 poison + 40 payments. Spark was stopped (SIGKILL) at a planned point, then restarted normally.

| Killed at | Batch | Restart: bronze skipped | Restart: DLQ skipped | Restart: silver entries already there | Restart: payment events already there | Quality |
|---|---:|---:|---:|---:|---:|---|
| before bronze | 0 | 0 | 0 | 0 | 0 | pass |
| after bronze | 1 | 1 | 0 | 0 | 0 | pass |
| after DLQ | 2 | 1 | 1 | 0 | 0 | pass |
| after silver entries | 3 | 0 | 0 | **80** (all of them) | 0 | pass |
| half-way through gold | 4 | 0 | 0 | **80** | **40** | pass |

"Already there" means the replayed batch's MERGE found the row and wrote nothing. After a restart, gold is rebuilt from silver for those days, so a half-finished gold rebuild is replaced, not added to.

**Schema change** (`add_schema_field`, run from a wipe, **PASSED, prove 22/22**, 299 s):

| | Result |
|---|---|
| Flyway before / after | V7 / **V8**, applied while the bank was running |
| Payments before / after the change | 30 / 30 |
| Columns silver added itself | `silver.entries.currency`, `silver.payment_events.currency` |
| Silver entries | 68 from before V8: currency NULL. 60 from after: currency INR. |
| Poison from the change | 0 |
| Time travel to the before-V8 proof | **TIME TRAVEL OK**, with the old schema (no currency column) |

**Full Break the Bank from a wipe (Dec 10, 2026, 99.3 min): 11 of 12 scenarios PASSED, and prove PROVED 22/22 after every one of the 12.** Report: `data/chaos/break-the-bank-20261210-223724.json`.

| Scenario | own checks | prove | seconds |
|---|---|---|---:|
| judge_can_fail | PASS (46 corruptions + 5 on a real database) | 22/22 | 37 |
| same_payment_100_times | PASS | 22/22 | 10 |
| opposite_transfers | PASS | 22/22 | 48 |
| switch_timeout_after_money | PASS | 22/22 | 54 |
| kill_ledger_mid_payment | PASS | 22/22 | 90 |
| kill_debezium_and_kafka | PASS | 22/22 | 117 |
| consumer_dupes_and_reorder | PASS | 22/22 | 68 |
| settlement_faults | PASS | 22/22 | 63 |
| settlement_file_attacks | PASS | 22/22 | 32 |
| **kill_spark_mid_batch** | PASS, all 5 points (table below) | 22/22 | 1,541 |
| poison_event | PASS (39/39 in the DLQ with the right reason) | 22/22 | 228 |
| **add_schema_field** | **FAIL**: a lake run died, "Cannot allocate memory" (section 3, item 8) | 22/22 | 205 |

The mid-stream restarts in the full run:

| Killed at | Batch | Bronze skipped | DLQ skipped | Silver entries already there | Payment events already there | What a reader saw at the kill |
|---|---:|---:|---:|---:|---:|---|
| before bronze | 10 | 0 | 0 | 0 | 0 | |
| after bronze | 11 | 1 | 0 | 0 | 0 | |
| after DLQ | 12 | 1 | 1 | 0 | 0 | |
| after silver entries | 10 | 0 | 0 | 80 | 0 | gold still whole (both tables 81,901,795 paise) |
| half-way through gold | 11 | 0 | 0 | 80 | 40 | **gold torn**: movement 82,100,923 vs flow 82,004,662 paise |

The last row is the plan's "done when". At the kill, a reader saw the two gold tables disagree by 96,261 paise, because one was rebuilt and the other not. After the restart, the quality checks passed and prove P22 found **gold = ledger to the paisa**. The final picture: 3,150 payments, 6,609 entries, 10,692 Kafka messages, all in bronze; 49 in the DLQ; 6,609 silver entries; 78 gold rows.

**`add_schema_field` on its own, three attempts from a wipe:**

| When | Result | Why |
|---|---|---|
| 20:47, alone | **PASS, prove 22/22** (table above) | |
| 22:31, last of the full run | FAIL | Docker VM refused Spark memory (section 3, item 8) |
| 22:47, alone, with the retry fix | FAIL, prove "no picture" | the whole VM froze: every host-to-VM connection timed out at 22:53 (Docker's log), the Spark run lost its container (exit 125), and the switch timed out |

So the scenario's logic is proven once. The two failures are the laptop's VM running out of memory while other stacks share it. A clean full run needs more memory for the VM (section 4).

## 3. Failures met and fixed

1. **A self-test replay check compared a value with itself.** It counted rows before and after the replay by re-reading the same moment, so it could never fail. Replaced with a count of snapshots that added rows; it must be zero after a replay.
2. **The Spark self-test crashed ("Cannot allocate memory")** when it ran at the same time as the Maven Testcontainers run. Run alone, it passes. The two must not share the 3 GB Docker VM.
3. **A Java test was flaky once** (`LedgerApiTest` saw 202 instead of 201) under the same load. It passed when rerun with `OutboxTest`, without the Spark self-test running beside it.
4. **The quality checks took 191 s.** Each check re-read its tables from Iceberg. Now every table is read once into memory and the checks run 4 at a time: **71 s**, then **about 12-29 s** on Break the Bank-sized data.
5. **The first Break the Bank trial was stopped by Docker Desktop quitting** (19:42, a clean "shutting down engines" right after the laptop resumed from a pause), then the lid was closed. Nothing about the code; the run was repeated after a restart.
6. **The next start failed with "no main manifest attribute".** A ledger left over from the stopped trial kept the jar locked, so the build failed half-way and left a new but plain jar. The chaos check "the jar is newer than the code" then said up to date. Fixed: `stack.runnable()` now also checks the jar's manifest names Spring Boot's launcher.
7. **The prove database test hit a missing entry** (`KeyError`) after a corruption deleted one. The test bank builder now skips missing rows, as a real silver would just lack them.
8. **Full run: `add_schema_field` failed because the Docker VM ran out of memory.** Spark read an Iceberg metadata file and the operating system answered "Cannot allocate memory" (`IOException`, not a Java heap error). At the same time, two other projects' containers were running in the same 3 GB WSL VM, and swap was 933 of 1,024 MB used. The container caps already add up to more than the VM (Postgres 350 + Kafka 800 + Connect 700 + switch 120 + Spark 1,800 = 3.77 GB). Fixed in code: `run_lake` retries a catch-up **once** after exactly this error and records it in `memory_retries`. Any other failure still stops at once. The retry is safe because a restarted catch-up writes nothing twice, which `kill_spark_mid_batch` proves at five points. The lasting fix is more RAM for the VM (`.wslconfig`) or not running other stacks during `hawk chaos`. That is your call (section 4).

## 4. Known limits

- **Speed.** A silver batch of about 100 events takes about 33 s: each step is its own Spark job plus an Iceberg commit (evolve 2 s, entries MERGE 5 s, payment events MERGE 5 s, payments recompute 10 s, find dates 2 s, gold 7 s). Bronze is about 15-40 s and Spark start-up about 60 s. So each prove in Break the Bank pays about 2-3 minutes of lake time.
- **Memory.** The WSL VM is capped at 3 GB (`.wslconfig`, set for another project). Hawk's caps add up to 3.77 GB, and other projects' containers share the VM. Spark can then be refused memory. A catch-up retries once; a second refusal fails the run. Raising the cap to 4-5 GB (the laptop has 15.8 GB) or stopping other stacks during `hawk chaos` would remove this.
- **Gold uses one business day per event**: India time, fixed +05:30. India has no daylight saving, so a fixed offset is exact.
- **Settlement position and break-summary gold are not built.** Recon does not publish events, and gold must be rebuildable from bronze alone.
- **A payment without its creation event is not in gold.** Its day is unknown. Quality check Q07 and prove P21 both flag it.
- The judge's reader still refuses Iceberg delete files. Every Phase 8 table is copy-on-write, so none are written.
- Renaming or removing an event field needs a v2 contract and topic. The compatibility test fails otherwise.

## 5. Your part

- Summary in your own words, a 60-second explain-back, and one rewrite without AI. A good size: `merge_new()` in `silver_gold.py`, or `gold_totals()` in `checks.py`.
- Explain-back topics:
  - why bronze uses a snapshot tag but silver uses `MERGE ON event_id`;
  - why a batch is de-duplicated **before** the MERGE;
  - why gold rebuilds whole days instead of adding to them, and why the days come from the input batch;
  - why `created_at` stays NULL until the creation event arrives;
  - why a new field must be optional, and how Iceberg adds a column without rewriting data;
  - what a snapshot id is, and how time travel re-checks an old proof;
  - why the pipeline's own quality checks are not part of `hawk prove`.

## 6. The final full run (Dec 23, 2026)

| Scenario | own checks | prove | seconds |
|---|---|---|---:|
| judge_can_fail | PASS | 22/22 | 18 |
| same_payment_100_times | PASS | 22/22 | 2 |
| opposite_transfers | PASS | 22/22 | 13 |
| switch_timeout_after_money | PASS | 22/22 | 44 |
| kill_ledger_mid_payment | PASS | 22/22 | 39 |
| kill_debezium_and_kafka | PASS | 22/22 | 87 |
| consumer_dupes_and_reorder | PASS | 22/22 | 50 |
| settlement_faults | PASS | 22/22 | 30 |
| settlement_file_attacks | PASS | 22/22 | 20 |
| kill_spark_mid_batch | PASS | 22/22 | 1,089 |
| poison_event | PASS | 22/22 | 154 |
| add_schema_field | PASS | 22/22 | 284 |

**The attempt before it failed, and it found a real flaw.** In `kill_debezium_and_kafka`, Kafka did not have every event within 300 s.

- **Cause:** after Kafka was killed, Kafka Connect came back but gave Debezium no work for exactly 300 s (its log: `delay=300000`). That is Connect's default wait for a lost worker to return. It makes sense with several workers; Hawk has one.
- **Effect:** events came 5 minutes late. None was lost, and prove passed.
- **Fix:** `CONNECT_SCHEDULED_REBALANCE_MAX_DELAY_MS: 10000` in `compose.yaml`.
- **Not proven:** the new value is loaded (seen in Connect's log), but the wait has not come up again, so 10 s was never measured. The scenario has passed twice since. Two attempts to force the wait (Connect frozen for 45 s, Kafka dead for about 90 s) did not trigger it.
