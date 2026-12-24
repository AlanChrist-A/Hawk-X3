# Phase 0 Results: Can the stack run and survive a crash?

**Date:** Dec 2, 2026. **Result: passed.** Every number below was measured on this laptop. None are estimates.

## 1. Pinned versions

All versions are in [`versions.env`](../versions.env). They were checked on Docker Hub, quay.io and Maven Central on Dec 2, 2026.

| Part | Version | Why this one |
|---|---|---|
| Postgres | 16.16 | Newest 16.x image |
| Kafka | 4.3.2 (KRaft, one node) | Debezium 3.6.4 is built against Kafka 4.3.0 |
| Debezium on Kafka Connect | 3.6.4.Final | Newest 3.6 release; Connect reported version 4.3.0 |
| Spark | 4.1.4, Scala 2.13, Java 21, Python 3 | Matches the plan's Spark 4.1 |
| Iceberg Spark runtime | 1.12.0 for Spark 4.1 / Scala 2.13 | Newest release on Maven Central |
| Postgres JDBC driver | 42.7.15 | Newest release |

## 2. Test 1: CDC consumer crash test

**Command (with the `core` profile running):** `uv run python -m hawk.phase0.crash_test`

**Flow:** Postgres → Debezium → Kafka → [`crash_consumer.py`](../src/hawk/phase0/crash_consumer.py) → SQLite sink

| Measure | Value |
|---|---|
| Rows inserted in Postgres | 10,000 (2,509,499,942 paise) |
| Rows saved when the consumer was hard-killed | 5,000 |
| Rows in the sink after restart | **10,000 (2,509,499,942 paise)** |
| Missing rows | **0** |
| Duplicates dropped | 0 in this run |

The report is saved in `data/phase0/crash-test-run-20261202-194803.json`.

**Honest note on duplicates:** the kill landed after a batch was fully committed, so Kafka sent no duplicates this time. Duplicates only happen if a crash lands between "save to SQLite" and "commit the Kafka offset". The consumer is still built for that case: the `PRIMARY KEY` combined with `INSERT OR IGNORE` drops repeats. A test that forces a crash at exactly that point belongs in Phase 4 (Break the Bank).

## 3. Failure reproduced: the restarted consumer read nothing

The **first** run failed, with 5,000 rows "missing". The bug was in the test, and no data was lost:

- Kafka still held all 10,000 events. `kafka-consumer-groups.sh` showed a saved position of 5,000 and a lag of 5,000 (events not yet read).
- **Cause:** the killed consumer never said goodbye, so Kafka kept its partition reserved until its **session timeout** ran out (45 seconds by default). The restarted consumer's 15-second idle timer ran out first, while it was still waiting, so it quit before reading anything.
- **Fix:** the idle timer now starts only after Kafka assigns a partition (`on_assign`), and `session.timeout.ms` is lowered to 10 seconds so a dead consumer is noticed sooner.
- **Lesson:** after a crash, a new consumer in the same group waits about one session timeout before it gets any data. That is normal Kafka behaviour, so code must not mistake that wait for "no more data".

## 4. Test 2: Spark + Iceberg

**Command:** `docker compose --env-file versions.env --profile lake run --rm spark-iceberg-smoke`

| Measure | Value |
|---|---|
| Rows written and read back | 1,000 of 1,000 |
| Total paise | 50,050,000 (expected 50,050,000) |
| Iceberg snapshot ID | 3038571543730692916 |
| Run time (including Spark startup and jar download) | 64 s |
| Files on the laptop | `data/warehouse/phase0/smoke/`: 2 Parquet data files plus metadata JSON and Avro manifest files |

The Iceberg catalog (the table list) is stored in the `iceberg_catalog` Postgres database through the JDBC catalog. MinIO is not needed.

## 5. Measured memory (Docker `docker stats`)

| Service | Plan budget | Measured | Notes |
|---|---:|---:|---|
| Postgres | 350 MB | 35-50 MB | Light at this load |
| Kafka | 800 MB | 346-441 MB | Highest value seen during the crash test |
| Kafka Connect + Debezium | 700 MB | 500-700 MB | **Reached 699.8 of its 700 MB cap at idle.** It was not killed (OOMKilled = false). Watch this in Phase 4; if it gets killed, raise the cap to 900 MB. |
| Spark smoke job | 1,800 MB | peak about 819 MB | Sampled once per second, so the true peak may be slightly higher |
| **`core` profile total** | 2.5 GB planned | **about 1.2 GB peak** | Ledger and simulators are not built yet |
| **`lake` test total** (Postgres + Spark) | | **about 0.9 GB peak** | |

Windows reported about 1.1 GB free once Docker Desktop was running. Docker's Linux VM reserves memory as one block, so Windows "free RAM" is not the same as the container numbers above.

## 6. Where to run it

**Result: this laptop is enough for Phase 0 and the next phases.** Both profiles fit well under the 3.5 GB cap. Codespaces or a cloud VM is not needed for now. Check again when Spark streams real ledger data in Phase 7.

## 7. Still to do (your part of Phase 0)

- Write in your own words what Phase 0 proved (the learning rule).
- Give a 60-second explain-back covering CDC, replication slot, consumer group, offset commit and session timeout.
