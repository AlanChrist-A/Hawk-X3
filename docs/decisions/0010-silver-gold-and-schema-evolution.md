# 0010: Silver, gold, data quality and safe schema evolution

**Date:** Dec 10, 2026. **Status:** accepted. **Phase:** 8.

## Context

Phase 7 copied every Kafka message into Iceberg bronze, unchanged. Bronze is a faithful record, but nobody can answer "how much money moved yesterday?" from raw JSON. Phase 8 builds the next two layers:

- **silver**: clean, typed rows, one per ledger entry and per payment;
- **gold**: daily totals that people and the risk model (Phase 10) read.

The plan's test: **replay the same batch, add late events, change a schema field.** It is done when **gold totals exactly match the ledger after a mid-stream restart.**

Three technical choices were taken with my recommended options (the user asked me to decide technical questions myself from now on):

1. The schema change is a real Flyway migration (V8) applied to the running bank, not fake events.
2. Gold uses the **India** business day (IST, +05:30).
3. Gold is built only from Kafka events. Settlement position and break summary wait until recon publishes events.

## Decisions

### 1. One Spark run for all layers

`bronze_job.py` runs bronze, then calls `silver_gold.catch_up()` in the same Spark session. Silver reads bronze with **Iceberg's own streaming source**, which has its own checkpoint (`checkpoints/silver`), the same way bronze reads Kafka.

**Why:** Spark's start-up costs about a minute (Decision 0009). A second container per catch-up would double that in every Break the Bank prove. `HAWK_LAKE_LAYERS=bronze` still runs bronze alone.

### 2. The tables

| Table | One row per | Key | Partitioned by |
|---|---|---|---|
| `hawk.silver.entries` | ledger entry event | `event_id` | `business_date` |
| `hawk.silver.payment_events` | payment state event | `event_id` | `business_date` |
| `hawk.silver.payments` | payment, current state | `payment_id` | none |
| `hawk.gold.daily_account_movement` | India day and account | (day, account) | `business_date` |
| `hawk.gold.daily_money_flow` | India day and journal kind | (day, kind) | `business_date` |
| `hawk.gold.daily_payments` | creation day, type and state | (day, type, state) | `business_date` |
| `hawk.quality.checks` | quality check per run | (run, check) | none |

Every table is **copy-on-write**: MERGE and gold rebuilds rewrite whole data files and never write Iceberg "delete files". That keeps the judge's hand-written reader simple, and it refuses delete files loudly if it ever sees one.

### 3. Replay safety: MERGE in silver, rebuild in gold

Each layer protects itself against a replayed micro-batch in its own way.

| Layer | How a replayed batch changes nothing |
|---|---|
| bronze | snapshot tag `hawk.ingest-batch` (Decision 0009): no business key exists for "a Kafka offset" |
| silver events | `MERGE INTO ... ON event_id WHEN NOT MATCHED THEN INSERT`: an event already there is skipped |
| silver payments | recomputed from the payment's whole event history (highest version wins), merged only when newer |
| gold | every touched business day is **rebuilt** from silver in one atomic `overwrite(business_date IN ...)` |

Before the MERGE, a batch is cut down to **one copy per `event_id`** (the earliest offset), because Debezium can send the same event twice. Without that, two copies would both be "not matched" and both be inserted.

The days to rebuild come from the **input** batch, not from what was new. So if a crash hit between the silver MERGE and the gold rebuild, the replay (which finds nothing new in silver) still rebuilds those days.

### 4. Late and out-of-order events

- A **late** event, for example yesterday's arriving after today's, rebuilds yesterday's gold rows, because its day is in the batch.
- A payment's events can arrive **out of order**. `silver.payments` takes the state of the highest `version`, whatever order they came in.
- `created_at` comes from the creation event (`from_state` NULL). Until that event arrives, it is NULL and the payment is not counted in gold, because its day is unknown. When the creation event arrives, the row is updated and its day is rebuilt.

The Spark self-test proves each of these on scratch tables (`hawk lake selftest`).

### 5. Safe schema evolution (the "add a schema field" test)

The rule, already in every contract's title: **within v1, only add optional fields.**

- **V8** (`V8__event_currency.sql`) replaces the two outbox trigger functions with copies that add `"currency": "INR"`.
- **The contracts** list `currency` as an optional `enum: ["INR"]`. Old events without it stay valid in both validators. Five new agreed cases cover INR, USD, a number, and JSON null.
- **`tests/lake/test_schema_compat.py`** compares each contract with its frozen first version (`tests/lake/schema_baseline/`). It fails if any of these happen:
  - a field is removed;
  - a rule changes;
  - the required list changes;
  - a new field is required;
  - an old good event stops being good.
- **Silver** adds a column when an event carries a **contract** field it has no column for (`ALTER TABLE ADD COLUMN`). Iceberg writes only new metadata: no data file is rewritten, and older rows read NULL. Fields that are not in the contract are ignored by silver and stay in bronze.
- **Break the Bank** starts a fresh ledger with `--spring.flyway.target=7`. The new `add_schema_field` scenario then restarts the ledger without the cap, so Flyway applies V8 to the running bank, as a real rolling deployment would.

### 6. Data quality checks inside the pipeline

After every run, `silver_gold.quality()` runs 13 checks and appends the results to `hawk.quality.checks`:

- unique event ids and entry ids;
- positive amounts;
- balanced journals;
- no account sequence gaps;
- legal payment paths;
- creation events present;
- parsed timestamps;
- gold equals silver (3 tables);
- silver equals bronze's valid events;
- no event id arriving twice with different bytes.

`hawk lake run` exits 1 if any check fails.

**These are the pipeline's own early warnings.** `hawk prove` never reads them. The judge re-derives silver and gold from the **ledger** itself (P21, P22). The legal-moves table is written twice on purpose: once in the pipeline and once in the judge.

### 7. The judge: P21 and P22 (H12)

- **P21: silver equals the ledger, field for field.** It checks:
  - every outbox entry event has one silver row with the ledger entry's amount, side, account, sequence, balance, time, India day and currency;
  - every payment event is in silver with its state and version;
  - every published payment is in `silver.payments` with its ledger state, version and creation time;
  - nothing is duplicated or invented.
- **P22 (H12): gold totals equal the ledger totals, to the paisa.** It compares:
  - per India day and account: debits, credits and entry count;
  - per day and journal kind: journals, entries, debits and credits;
  - per creation day, type and state: payment count and paise;
  - every account's balance summed from gold against the ledger's stored balance;
  - gold debits against gold credits.

The judge computes the India day itself: a fixed `+05:30`, the same constant as Spark's `HAWK_BUSINESS_TZ`. It reads silver and gold by hand (`lakeread.py`), matching Parquet columns by **Iceberg field id**, so a column added by evolution reads None in older files.

The test bank starts at 23:59:40 IST, so its history crosses India's midnight inside one UTC day. A corruption that puts gold on the UTC day fails P22.

### 8. Snapshot ids in every proof, and time travel

Every prove report saves `picture.lake_snapshot_ids` (bronze, DLQ, all six silver and gold tables) and P22's gold totals.

`hawk lake timetravel <report>` re-reads silver and gold **at those snapshot ids** and checks that they give exactly the totals the report measured. It also prints which columns silver has gained since then. Hawk never expires Iceberg snapshots, so any past proof stays checkable.

### 9. Not done here, on purpose

- **Settlement position and break-summary gold.** Recon's tables are not published to Kafka. Building them from a JDBC read would break "gold can be rebuilt from bronze alone". They wait until recon publishes events.
- **Risk training features** are Phase 10.

## Consequences

- `hawk prove` has 22 checks, and nothing is listed as not built (H1-H12 are all checked).
- Break the Bank has 12 scenarios: the Spark kill covers 5 points (3 bronze, 2 silver/gold), plus `add_schema_field`.
- Every catch-up now also builds silver and gold and runs the quality checks, so each prove in Break the Bank takes longer (see PHASE8_RESULTS.md for measured times).
- Renaming or removing an event field still needs a v2 contract and topic. The compatibility test enforces that.
