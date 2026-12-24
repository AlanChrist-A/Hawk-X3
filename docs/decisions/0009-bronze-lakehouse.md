# 0009: The bronze lakehouse (Spark + Iceberg) and its dead-letter table

**Date:** Dec 10, 2026. **Status:** accepted. **Phase:** 7.

## Context

Phases 4-6 put every ledger event on Kafka and proved none is lost. Kafka is not a place to keep history forever, and analysts cannot query it. Phase 7 copies Kafka into a lakehouse **bronze** layer: an Iceberg table that keeps every message exactly as it arrived, so later layers (silver and gold, Phase 8) can be rebuilt from it at any time.

The plan's test for this phase: **kill Spark in the middle of a batch, restart it, and every Kafka event must be in bronze, once.**

Two choices were made with the user before building:

- A bad ("poison") message is kept in bronze **and** copied to a dead-letter table with a reason.
- Break the Bank runs a bronze catch-up before every `hawk prove`, so P19 and P20 judge a fresh lake after every attack.

## Decisions

### 1. Catch-up runs, not an always-on stream

`src/hawk/lake/bronze_job.py` is Spark Structured Streaming with `Trigger.AvailableNow`: it reads everything new since its checkpoint, commits, and **exits**. `hawk lake bronze` (or `hawk prove --catch-up-bronze`, or Break the Bank) runs it in a throwaway container (`docker compose run --rm spark-lake`).

**Why:** a laptop cannot keep a 1-2 GB Spark JVM alive all day next to Postgres, Kafka, Connect and the ledger. The streaming machinery (checkpoint, micro-batches, offsets) is the same as an always-on stream; only the trigger differs. On AWS the same job can run continuously.

**Cost:** every run pays Spark's start-up, about **60 s even when there is nothing new** (about 14 s resolving packages, 25 s starting Spark, 7 s opening the tables). That made Break the Bank slower than estimated (see PHASE7_RESULTS.md).

### 2. Bronze keeps everything; the DLQ is a table, not a Kafka topic

| Table | Rows |
|---|---|
| `hawk.bronze.events` | every Kafka message, byte for byte, plus `valid` and `reject_reason` |
| `hawk.bronze.dlq` | only the bad ones, with `reject_reason` |

ARCHITECTURE.md section 8.1 had planned a Kafka topic `hawk.dlq.v1`. It was replaced by the Iceberg table.

**Why:**
- Bronze is the record of what Kafka held. Dropping a bad message from it would make "every Kafka message is in bronze" impossible to check.
- A DLQ table is queryable with SQL and time-travel, and lands in the **same** job as bronze, so there is no second producer that could fail half-way.
- A bad message never blocks the topic: it is classified, stored and passed. The good messages behind it land in the same batch.

### 3. Exactly once without a transaction across two tables

Spark's checkpoint writes `offsets/N` **before** batch N and `commits/N` **after** it. A crash in between makes Spark replay batch N with the same offsets. Iceberg has no transaction across two tables, so a replay could write bronze twice.

The fix: every commit carries a snapshot property `hawk.ingest-batch = "<query id>:<batch id>"`. Before writing a table, the job looks for that tag among the table's **current-ancestor** snapshots and skips the write if it is there. Bronze and DLQ are checked separately, so a crash between the two commits is also safe.

**Why not MERGE on (topic, partition, offset)?** It would also work, but rewrites files on every batch and gets slower as bronze grows. The tag check reads only snapshot metadata.

The chaos scenario `kill_spark_mid_batch` SIGKILLs the container at all three gaps (before bronze, after bronze, after DLQ) and checks the replay skipped exactly the commits that had landed.

### 4. Two validators, written separately, that must agree

| Validator | Where | Language |
|---|---|---|
| The bronze job | `bronze_job.py` | Spark SQL with the Spark 4 VARIANT type (`try_parse_json`, `variant_get`) |
| The judge | `src/hawk/prove/contract.py` | plain Python |

Both read the rules from `schemas/events/*.json` (only `type`, `const`, `enum`, `minimum`; anything else is refused). Both must give the same reason for every case in `tests/lake/contract_cases.json` (41 cases: 5 good, 36 poison of every kind). Reasons, first match wins: `NOT_JSON`, `NOT_OBJECT`, `WRONG_TYPE`, `MISSING:<field>`, `BAD:<field>`.

**Why:** if the judge reused the job's code, a bug in it would pass both. Same rule as decision 0008: the judge never reuses the code it judges. The Spark selftest (`hawk lake selftest`) agreed on all 41 cases at the first try.

### 5. The judge reads Iceberg by hand, without Spark

`src/hawk/prove/lakeread.py` follows the Iceberg spec itself: catalog row → metadata JSON → manifest list (Avro) → manifests (Avro, skipping deleted entries) → Parquet files, using `fastavro` and `pyarrow`. It checks row counts against the manifests' `record_count`. It refuses tables with delete files (exit 2, "cannot read").

**Why:** `hawk prove` must stay a 20-second command with no JVM, and must not trust Spark's view of Spark's own output.

### 6. Two new checks

| Check | Must be |
|---|---|
| P19 bronze complete | every Kafka message is in bronze exactly once, with the same key and value (sha256). Messages newer than prove's Kafka read, or already deleted by Kafka's retention, are not judged. |
| P20 poison quarantined | every message the judge calls bad is in the DLQ with the judge's reason; no good one is; bronze's `valid` and `reject_reason` agree with the judge. |

P13 (outbox → Kafka) now counts only valid events. Poison is P20's job.

### 7. Read access for the judge

The Iceberg catalog lives in its own Postgres database, `iceberg_catalog`, owned by `hawk`. `runner.grant_audit_read()` gives `hawk_audit` CONNECT and SELECT there, including **default privileges** for tables Iceberg creates later. This differs from decision 0008 (no default privileges on the bank's database) on purpose: the catalog's tables are created by the Iceberg library, not by our migrations, so there is no migration to add a grant to.

## Consequences

- `hawk prove` now has 20 checks. Break the Bank has 11 scenarios. Only "add a schema field" remains (Phase 8).
- Each catch-up adds about 60 s; a full Break the Bank run is about 25-30 minutes instead of 18-20.
- The lake lives in `data/warehouse` (files) and `data/lake` (checkpoint, logs). Break the Bank wipes both, together with the Docker volumes.
