"""silver_gold.py - Phase 8: builds the SILVER and GOLD lakehouse tables from bronze, and checks their quality.

Runs INSIDE the Spark container, in the same run as bronze (bronze_job.py calls catch_up() after its own
work), so one run pays Spark's start-up time once.

The layers (ARCHITECTURE.md 11.1):
  bronze  hawk.bronze.events          every Kafka message, unchanged (Phase 7)
  silver  hawk.silver.entries         one clean, typed row per ledger entry event (event_id unique)
          hawk.silver.payment_events  one clean, typed row per payment state event (event_id unique)
          hawk.silver.payments        one row per payment: its CURRENT state (highest version)
  gold    hawk.gold.daily_account_movement  per India business day and account: debits, credits
          hawk.gold.daily_money_flow        per business day and journal kind: journals, debits, credits
          hawk.gold.daily_payments          per business day the payment was CREATED, type and state
  quality hawk.quality.checks          the result of every data quality check, every run

How a micro-batch works (silver_batch):
  1. Spark streams NEW bronze commits (Iceberg's own streaming source; its position is saved in
     checkpoints/silver, exactly like bronze's Kafka position).
  2. Only events bronze called valid go on; poison stays in bronze and the DLQ.
  3. Parse each event's JSON into typed columns. Keep ONE copy per event_id (Debezium can send the
     same event twice, at two offsets).
  4. MERGE INTO silver ... ON event_id WHEN NOT MATCHED THEN INSERT. A replayed batch finds every
     event already there and inserts nothing. That is why silver needs no snapshot tag (bronze does):
     MERGE by a business key is idempotent by itself.
  5. silver.payments is recomputed for the payments this batch touched, from their WHOLE event history
     (the highest version wins), so events arriving out of order still give the right final state.
  6. Gold is REBUILT for every business date this batch touched, from silver, in one atomic overwrite
     per table. A late event (for yesterday) therefore updates yesterday's gold row.
Crash safety: every step is safe to run twice. Killed anywhere? The restart replays the batch, and
  MERGE / recompute / rebuild give the same tables as a run that never crashed. The kill test proves it.
Schema evolution (the "add a field" rule, schemas/events/*.json): when an event carries a field its
  contract allows but silver has no column for yet, silver adds the column (Iceberg ALTER TABLE ADD
  COLUMN: no data file is rewritten; old rows read it as NULL). Fields NOT in the contract are ignored
  here (they stay in bronze, byte for byte).
Business date: the India calendar day (CHANGE ME: HAWK_BUSINESS_TZ). India has no daylight saving, so a
  fixed +05:30 is exact; the judge uses the same rule.
Safe to change: the CHANGE ME settings. CAREFUL: gold must only ever be built FROM silver, never from
  Kafka or bronze directly, or "gold totals match silver" would stop meaning anything.
"""

from __future__ import annotations  # Modern type hints.

import json  # Contracts and the summary.
import os  # Settings from environment variables.
import time  # Timing.
from collections.abc import Callable  # The pause hook bronze_job passes in.
from concurrent.futures import ThreadPoolExecutor  # Quality checks run a few at a time.
from dataclasses import dataclass  # The table names.
from datetime import date  # Business dates.
from pathlib import Path  # Contract files.

from pyspark.sql import DataFrame, SparkSession, Window  # Spark's table type and windows.
from pyspark.sql import functions as F  # Column helpers.

SCHEMAS = Path("/work/schemas/events")  # Mounted read-only from the repository.
BUSINESS_TZ = os.environ.get("HAWK_BUSINESS_TZ", "+05:30")  # CHANGE ME: the bank's calendar (India, no DST).
CHECKPOINT = os.environ.get("HAWK_SILVER_CHECKPOINT", "/lake/checkpoints/silver")  # Silver's bronze position.
MAX_FILES = os.environ.get("HAWK_SILVER_MAX_FILES", "50")  # CHANGE ME: bronze data files per silver micro-batch.
# Topics, and the contract file for each.
ENTRIES_TOPIC, PAYMENTS_TOPIC = "hawk.ledger.entries.v1", "hawk.ledger.payments.v1"
CONTRACT = {ENTRIES_TOPIC: "ledger.entry.posted.v1.json", PAYMENTS_TOPIC: "payment.state.changed.v1.json"}
# Legal payment moves (ARCHITECTURE.md 5.4), written again here on purpose: the quality check must not
# borrow the judge's copy (prove/checks.py), or one typo would hide in both.
LEGAL_MOVES = [(None, "PENDING"), (None, "POSTED"), (None, "FAILED"), ("PENDING", "POSTED"),
               ("PENDING", "REVERSED"), ("POSTED", "REFUNDED")]


@dataclass(frozen=True)
# The names of all tables. The self-test uses the same code with other names.
class Tables:
    """Every table this file touches. The self-test uses a scratch set (namespace hawk.selftest)."""
    bronze: str | None = "hawk.bronze.events"  # None = no bronze to compare with (self-test).
    entries: str = "hawk.silver.entries"
    payment_events: str = "hawk.silver.payment_events"
    payments: str = "hawk.silver.payments"
    movement: str = "hawk.gold.daily_account_movement"
    flow: str = "hawk.gold.daily_money_flow"
    daily_payments: str = "hawk.gold.daily_payments"
    quality: str = "hawk.quality.checks"

    def all(self) -> list[str]:
        return [self.entries, self.payment_events, self.payments, self.movement, self.flow,
                self.daily_payments, self.quality]


PROD = Tables()

# ---------------------------------------------------------------------------------------------
# The silver data model. These columns are the v1 contract fields that existed when silver was
# designed (Phase 8). Fields added to a contract LATER become columns by schema evolution (evolve()).
# (name, SQL type). event_type and schema_version are left out: they are the same on every row.
# ---------------------------------------------------------------------------------------------
ENTRY_FIELDS = [("event_id", "STRING"), ("entry_id", "STRING"), ("journal_id", "STRING"),
                ("journal_kind", "STRING"), ("payment_id", "STRING"), ("account_id", "STRING"),
                ("account_seq", "BIGINT"), ("side", "STRING"), ("amount_paise", "BIGINT"),
                ("balance_after", "BIGINT"), ("trace_id", "STRING")]
# The columns taken from payment events.
PAYMENT_FIELDS = [("event_id", "STRING"), ("payment_id", "STRING"), ("payment_type", "STRING"),
                  ("from_state", "STRING"), ("to_state", "STRING"), ("version", "BIGINT"),
                  ("amount_paise", "BIGINT"), ("from_account", "STRING"), ("to_account", "STRING"),
                  ("rrn", "STRING"), ("failure_reason", "STRING"), ("original_payment_id", "STRING"),
                  ("trace_id", "STRING")]
NOT_COLUMNS = {"event_type", "schema_version", "occurred_at"}  # occurred_at becomes a TIMESTAMP below.
# Columns silver adds itself: when it happened, its India business day, and where the row came from.
DERIVED = ("occurred_at TIMESTAMP, business_date DATE, source_topic STRING, source_partition INT, "
           "source_offset BIGINT, bronze_batch STRING, silver_batch STRING, loaded_at TIMESTAMP")
# CAREFUL: copy-on-write. MERGE and overwrite rewrite whole data files instead of writing "delete files".
# The judge reads Iceberg by hand and refuses delete files, and copy-on-write keeps reads simple.
PROPS = ("'format-version' = '2', 'write.merge.mode' = 'copy-on-write', 'write.update.mode' = 'copy-on-write', "
         "'write.delete.mode' = 'copy-on-write'")

stats = {"batches": 0, "events_in": 0, "entries_new": 0, "entries_already_there": 0,
         "payment_events_new": 0, "payment_events_already_there": 0, "payments_recomputed": 0,
         "gold_dates_rebuilt": [], "columns_added": []}


# Reads one contract.
def contract(topic: str) -> dict:
    return json.loads((SCHEMAS / CONTRACT[topic]).read_text())


# Contract type -> SQL type.
def sql_type(rule: dict) -> str:
    """The silver column type for one contract rule. CAREFUL: refuses anything it does not understand."""
    words = rule["type"] if isinstance(rule.get("type"), list) else ([rule["type"]] if "type" in rule else [])
    if "integer" in words or isinstance(rule.get("const"), int):
        return "BIGINT"
    if "string" in words or "enum" in rule or isinstance(rule.get("const"), str):
        return "STRING"
    raise ValueError(f"silver cannot map the contract rule {rule} to a column type")


# ---------------------------------------------------------------------------------------------
# Tables.
# ---------------------------------------------------------------------------------------------
def create_tables(spark: SparkSession, t: Tables) -> None:
    """Creates the namespaces and tables once. Partitioned by business_date: a rebuild of one day
    rewrites only that day's files."""
    for name in t.all():
        spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {name.rsplit('.', 1)[0]}")
    cols = lambda fields: ", ".join(f"{n} {ty}" for n, ty in fields)  # noqa: E731
    # Silver: one clean row per ledger entry.
    spark.sql(f"CREATE TABLE IF NOT EXISTS {t.entries} ({cols(ENTRY_FIELDS)}, {DERIVED}) USING iceberg "
              f"PARTITIONED BY (business_date) TBLPROPERTIES ({PROPS})")
    # One clean row per payment event.
    spark.sql(f"CREATE TABLE IF NOT EXISTS {t.payment_events} ({cols(PAYMENT_FIELDS)}, {DERIVED}) USING iceberg "
              f"PARTITIONED BY (business_date) TBLPROPERTIES ({PROPS})")
    # One row per payment with its newest state.
    spark.sql(f"""CREATE TABLE IF NOT EXISTS {t.payments} (
        payment_id STRING, payment_type STRING, state STRING, version BIGINT, amount_paise BIGINT,
        from_account STRING, to_account STRING, rrn STRING, failure_reason STRING, original_payment_id STRING,
        created_at TIMESTAMP,       -- occurred_at of the creation event (from_state NULL); NULL until it arrives.
        business_date DATE,         -- The India day of created_at: which gold day this payment counts on.
        events BIGINT,              -- How many state events silver holds for it.
        updated_at TIMESTAMP        -- occurred_at of its latest event.
    ) USING iceberg TBLPROPERTIES ({PROPS})""")
    # Gold: small tables with daily totals.
    spark.sql(f"""CREATE TABLE IF NOT EXISTS {t.movement} (
        business_date DATE, account_id STRING, debit_paise BIGINT, credit_paise BIGINT, entries BIGINT,
        rebuilt_at TIMESTAMP) USING iceberg PARTITIONED BY (business_date) TBLPROPERTIES ({PROPS})""")
    spark.sql(f"""CREATE TABLE IF NOT EXISTS {t.flow} (
        business_date DATE, journal_kind STRING, journals BIGINT, entries BIGINT, debit_paise BIGINT,
        credit_paise BIGINT, rebuilt_at TIMESTAMP) USING iceberg PARTITIONED BY (business_date)
        TBLPROPERTIES ({PROPS})""")
    spark.sql(f"""CREATE TABLE IF NOT EXISTS {t.daily_payments} (
        business_date DATE, payment_type STRING, state STRING, payments BIGINT, amount_paise BIGINT,
        rebuilt_at TIMESTAMP) USING iceberg PARTITIONED BY (business_date) TBLPROPERTIES ({PROPS})""")
    # The results of the quality checks.
    spark.sql(f"""CREATE TABLE IF NOT EXISTS {t.quality} (
        run STRING, check_id STRING, title STRING, bad BIGINT, examples STRING, checked_at TIMESTAMP)
        USING iceberg TBLPROPERTIES ({PROPS})""")


# Schema evolution: the contract has a new field? Then add a column by itself.
def evolve(spark: SparkSession, table: str, topic: str, events: DataFrame) -> list[str]:
    """Schema evolution: adds a column for every CONTRACT field that this batch's events carry and the
    table lacks. Returns the columns added. Iceberg only writes new metadata: no data file changes,
    and rows written before read the new column as NULL."""
    have = set(spark.table(table).columns)
    props = contract(topic)["properties"]
    new = [name for name in props if name not in have and name not in NOT_COLUMNS]
    added = []
    # Only if the new field has really appeared in the data.
    for name in new:
        seen = events.where(f"variant_get(v, '$.{name}', 'variant') IS NOT NULL").limit(1).count()
        if seen:
            spark.sql(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type(props[name])} "
                      f"COMMENT 'added by schema evolution from {CONTRACT[topic]}'")
            added.append(f"{table}.{name}")
    return added


# ---------------------------------------------------------------------------------------------
# One micro-batch: bronze rows -> silver -> gold.
# ---------------------------------------------------------------------------------------------
def parsed(spark: SparkSession, rows: DataFrame, topic: str, table: str, batch: str) -> DataFrame:
    """The valid events of one topic as silver rows: typed columns, one row per event_id, in the
    table's CURRENT column order (so a newly added column is filled too)."""
    events = rows.where(F.col("topic") == topic)
    # Turn each JSON event into typed columns, one after the other.
    columns = spark.table(table).schema
    typed = []
    for f in columns:
        name = f.name
        if name == "occurred_at":
            typed.append(F.expr("try_to_timestamp(variant_get(v, '$.occurred_at', 'string'))").alias(name))
        elif name == "business_date":
            typed.append(F.expr(f"to_date(from_utc_timestamp(try_to_timestamp(variant_get(v, '$.occurred_at', "
                                f"'string')), '{BUSINESS_TZ}'))").alias(name))
        # Where the row came from. With this every number can be traced back to one Kafka message.
        elif name == "source_topic":
            typed.append(F.col("topic").alias(name))
        elif name == "source_partition":
            typed.append(F.col("partition").alias(name))
        elif name == "source_offset":
            typed.append(F.col("offset").alias(name))
        elif name == "bronze_batch":
            typed.append(F.col("ingest_batch").alias(name))
        elif name == "silver_batch":
            typed.append(F.lit(batch).alias(name))
        elif name == "loaded_at":
            typed.append(F.current_timestamp().alias(name))
        else:  # A contract field. CAREFUL: variant_get fails loudly on a wrong type; bronze already checked types.
            ty = "bigint" if f.dataType.simpleString() == "bigint" else "string"
            typed.append(F.expr(f"variant_get(v, '$.{name}', '{ty}')").alias(name))
    # Now it is an ordinary table.
    out = events.select(*typed)
    # ONE copy per event_id: the earliest Kafka copy wins (a Debezium resend is a later offset).
    first = Window.partitionBy("event_id").orderBy("source_topic", "source_partition", "source_offset")
    return out.withColumn("_n", F.row_number().over(first)).where("_n = 1").drop("_n")


# MERGE = insert only rows that are not there yet. A repeated batch therefore adds nothing.
def merge_new(spark: SparkSession, table: str, src: DataFrame, view: str) -> tuple[int, int]:
    """MERGE the source into the table by event_id, inserting only events it does not have.
    Returns (new rows, rows that were already there). Counting first is only for the report."""
    src = src.persist()
    # Count what is new.
    total = src.count()
    new = src.join(spark.table(table).select("event_id"), "event_id", "left_anti").count()
    if total:
        src.createOrReplaceTempView(view)
        cols = ", ".join(src.columns)
        vals = ", ".join(f"s.{c}" for c in src.columns)
        spark.sql(f"MERGE INTO {table} t USING {view} s ON t.event_id = s.event_id "
                  f"WHEN NOT MATCHED THEN INSERT ({cols}) VALUES ({vals})")  # ONE atomic commit.
    src.unpersist()
    return new, total - new


# Works out the newest state of the payments that changed.
def recompute_payments(spark: SparkSession, t: Tables, payment_ids: list[str]) -> int:
    """silver.payments for these payments, from their WHOLE event history in silver. The highest
    version is the current state, whatever order the events arrived in."""
    if not payment_ids:
        return 0
    spark.createDataFrame([(p,) for p in payment_ids], "payment_id STRING").createOrReplaceTempView("affected")
    spark.sql(f"""
        CREATE OR REPLACE TEMP VIEW recomputed AS
        SELECT payment_id,
               max_by(payment_type, version) AS payment_type, max_by(to_state, version) AS state,
               max(version) AS version, max_by(amount_paise, version) AS amount_paise,
               max_by(from_account, version) AS from_account, max_by(to_account, version) AS to_account,
               max_by(rrn, version) AS rrn, max_by(failure_reason, version) AS failure_reason,
               max_by(original_payment_id, version) AS original_payment_id,
               min(CASE WHEN from_state IS NULL THEN occurred_at END) AS created_at,
               min(CASE WHEN from_state IS NULL THEN business_date END) AS business_date,
               count(*) AS events, max_by(occurred_at, version) AS updated_at
        FROM {t.payment_events} WHERE payment_id IN (SELECT payment_id FROM affected)
        GROUP BY payment_id""")
    # Update only when something newer arrived: a higher version, or the creation event came late.
    # A replayed batch matches every row with nothing newer, so it changes nothing.
    spark.sql(f"""
        MERGE INTO {t.payments} t USING recomputed s ON t.payment_id = s.payment_id
        WHEN MATCHED AND (s.version > t.version OR s.events <> t.events
                          OR (t.created_at IS NULL AND s.created_at IS NOT NULL)) THEN UPDATE SET *
        WHEN NOT MATCHED THEN INSERT *""")
    return len(payment_ids)


# Builds gold again for the affected DAYS only. Building a day twice gives the same result.
def rebuild_gold(spark: SparkSession, t: Tables, entry_dates: list[date], payment_dates: list[date],
                 pause: Callable[[str], None]) -> None:
    """Rebuilds the gold rows of the given business dates from silver. Each table is ONE atomic
    overwrite of exactly those dates' rows, so a rerun gives the same result (idempotent)."""
    if entry_dates:
        e = spark.table(t.entries).where(F.col("business_date").isin(entry_dates))
        # Debits and credits in separate columns.
        debit = F.sum(F.when(F.col("side") == "D", F.col("amount_paise")).otherwise(0))
        credit = F.sum(F.when(F.col("side") == "C", F.col("amount_paise")).otherwise(0))
        (e.groupBy("business_date", "account_id")
          .agg(debit.alias("debit_paise"), credit.alias("credit_paise"), F.count("*").alias("entries"))
          .withColumn("rebuilt_at", F.current_timestamp())
          .writeTo(t.movement).overwrite(F.col("business_date").isin(entry_dates)))
        pause("mid_gold")  # Test-only crash point: one gold table rebuilt, the others not yet.
        (e.groupBy("business_date", "journal_kind")
          .agg(F.countDistinct("journal_id").alias("journals"), F.count("*").alias("entries"),
               debit.alias("debit_paise"), credit.alias("credit_paise"))
          .withColumn("rebuilt_at", F.current_timestamp())
          .writeTo(t.flow).overwrite(F.col("business_date").isin(entry_dates)))
    if payment_dates:
        # Payments per day, type and state.
        (spark.table(t.payments).where(F.col("business_date").isin(payment_dates))
          .groupBy("business_date", F.col("payment_type"), F.col("state"))
          .agg(F.count("*").alias("payments"), F.sum("amount_paise").alias("amount_paise"))
          .withColumn("rebuilt_at", F.current_timestamp())
          .writeTo(t.daily_payments).overwrite(F.col("business_date").isin(payment_dates)))


# One batch through silver and gold.
def silver_batch(df: DataFrame, batch_id: int, t: Tables, batch_name: str,
                 pause: Callable[[str, int, int], None]) -> None:
    """One micro-batch of bronze rows. Safe to run twice for the same batch (see the top of the file)."""
    spark = df.sparkSession
    t0 = time.time()
    # Only events bronze called valid. Poison never reaches silver (it is in the DLQ, P20).
    rows = (df.where("valid AND topic IN ('%s', '%s')" % (ENTRIES_TOPIC, PAYMENTS_TOPIC))
              .withColumn("v", F.expr("parse_json(CAST(value AS STRING))")).persist())
    # Nothing to do?
    n = rows.count()
    if n == 0:
        rows.unpersist()
        return
    stats["batches"] += 1
    stats["events_in"] += n
    at = lambda point: pause(point, batch_id, n)  # noqa: E731 - test-only crash points.
    # Measures how long each step takes.
    steps, last = {}, [time.time()]

    def step(name: str) -> None:  # Timing per step, printed at the end (PHASE8_RESULTS.md, speed).
        steps[name] = round(time.time() - last[0], 1)
        last[0] = time.time()

    step("read")
    # 1. Schema evolution first, so the new column exists before rows that carry it are merged.
    stats["columns_added"] += evolve(spark, t.entries, ENTRIES_TOPIC, rows.where(F.col("topic") == ENTRIES_TOPIC))
    # New columns first, so the data has a place to go.
    stats["columns_added"] += evolve(spark, t.payment_events, PAYMENTS_TOPIC,
                                     rows.where(F.col("topic") == PAYMENTS_TOPIC))
    step("evolve")
    # 2. Silver entries.
    entries = parsed(spark, rows, ENTRIES_TOPIC, t.entries, batch_name).persist()
    # Then the ledger entries...
    new, old = merge_new(spark, t.entries, entries, "src_entries")
    stats["entries_new"] += new
    stats["entries_already_there"] += old
    step("merge_entries")
    at("after_silver_entries")  # Test-only: entries merged, payment events not yet.
    # 3. Silver payment events, then the payments they touch.
    pay = parsed(spark, rows, PAYMENTS_TOPIC, t.payment_events, batch_name).persist()
    # ...then the payment events...
    new, old = merge_new(spark, t.payment_events, pay, "src_payment_events")
    stats["payment_events_new"] += new
    stats["payment_events_already_there"] += old
    step("merge_payment_events")
    # ...then the payments that changed...
    affected = [r[0] for r in pay.select("payment_id").distinct().collect()]
    stats["payments_recomputed"] += recompute_payments(spark, t, affected)
    step("recompute_payments")
    # 4. Gold: every business date this batch touched. Dates come from the INPUT batch, not from what was
    #    new, so a replay after a crash still rebuilds the dates the first attempt may not have finished.
    entry_dates = sorted({r[0] for r in entries.select("business_date").distinct().collect() if r[0]})
    # ...and in the end the days that must be built again. A late event can change yesterday.
    payment_dates = []
    if affected:
        spark.createDataFrame([(p,) for p in affected], "payment_id STRING").createOrReplaceTempView("affected")
        payment_dates = sorted({r[0] for r in spark.sql(
            f"SELECT DISTINCT business_date FROM {t.payments} WHERE payment_id IN (SELECT payment_id FROM affected) "
            "AND business_date IS NOT NULL").collect()})
    step("find_dates")
    rebuild_gold(spark, t, entry_dates, payment_dates, at)
    step("gold")
    stats["gold_dates_rebuilt"] = sorted({*stats["gold_dates_rebuilt"], *(str(d) for d in entry_dates + payment_dates)})
    # Give the memory back.
    entries.unpersist()
    pay.unpersist()
    rows.unpersist()
    print(f"silver batch {batch_id}: {n} events in {time.time() - t0:.1f} s; steps {steps}", flush=True)


# ---------------------------------------------------------------------------------------------
# Data quality: the pipeline's OWN checks of what it built. The judge (hawk prove) re-checks silver and
# gold against the LEDGER separately and never trusts these; these catch problems early, in the run.
# ---------------------------------------------------------------------------------------------
def quality(spark: SparkSession, t: Tables, run: str) -> list[dict]:
    """Runs every check, saves the results in the quality table, returns them. bad = 0 means pass."""
    # Speed (measured Dec 10: 191 s -> see PHASE8_RESULTS.md): each check used to re-read its tables from
    # Iceberg. The tables are small, so read each ONCE into memory and run all 13 checks on those copies.
    # Bronze only needs three columns; its large `value` bytes are hashed once here.
    cached, real = [], t
    # Load each table once and keep it in memory for all checks.
    views, counts = {}, {}
    for field_name in ("entries", "payment_events", "payments", "movement", "flow", "daily_payments", "bronze"):
        name = getattr(t, field_name)
        if name is None:
            continue
        df = spark.table(name)
        if field_name == "bronze":
            df = df.where("valid").select("event_id", "topic", F.sha2("value", 256).alias("value"))
        df = df.cache()
        counts[name] = df.count()  # Fill the cache now (and keep the row count for the summary).
        cached.append(df)
        views[field_name] = f"q_{field_name}"
        df.createOrReplaceTempView(views[field_name])
    t = Tables(**{**t.__dict__, **views})
    # The checks are tiny Spark jobs whose time is mostly scheduling, so run up to 4 at once (Spark allows
    # jobs from several threads). Results are still collected and reported in Q01..Q13 order.
    pool = ThreadPoolExecutor(max_workers=4)
    q = lambda sql: pool.submit(lambda: spark.sql(sql).collect())  # noqa: E731 - a Future of the rows.
    # The checks run at the same time; their results are collected below.
    pending = []

    def check(cid: str, title: str, rows) -> None:
        pending.append((cid, title, rows))

    # Each legal move as text, e.g. 'NEW>PENDING' (NEW = created). Text compares cleanly; NULLs would not.
    move = ", ".join(f"'{a or 'NEW'}>{b}'" for a, b in LEGAL_MOVES)
    # Each check is a query for BAD rows. No rows = passed.
    check("Q01", "every event_id is in silver once",
          q(f"SELECT event_id, count(*) FROM {t.entries} GROUP BY 1 HAVING count(*) > 1 UNION ALL "
            f"SELECT event_id, count(*) FROM {t.payment_events} GROUP BY 1 HAVING count(*) > 1"))
    check("Q02", "every ledger entry is in silver once",
          q(f"SELECT entry_id, count(*) FROM {t.entries} GROUP BY 1 HAVING count(*) > 1"))
    check("Q03", "every amount is a whole number of paise above zero",
          q(f"SELECT event_id, amount_paise FROM {t.entries} WHERE amount_paise IS NULL OR amount_paise <= 0 "
            f"UNION ALL SELECT event_id, amount_paise FROM {t.payment_events} "
            "WHERE amount_paise IS NULL OR amount_paise <= 0"))
    check("Q04", "every journal's debits equal its credits",
          q(f"SELECT journal_id, sum(CASE side WHEN 'D' THEN amount_paise ELSE -amount_paise END) AS gap "
            f"FROM {t.entries} GROUP BY 1 HAVING gap <> 0"))
    check("Q05", "every account's sequence is 1, 2, 3 ... with no gap",
          q(f"SELECT account_id, count(*), count(DISTINCT account_seq), min(account_seq), max(account_seq) "
            f"FROM {t.entries} WHERE account_seq IS NOT NULL GROUP BY 1 "
            "HAVING count(*) <> max(account_seq) OR count(DISTINCT account_seq) <> count(*) OR min(account_seq) <> 1"))
    check("Q06", "every payment's events form a legal path, in version order",
          q(f"""SELECT payment_id, version, from_state, to_state, prev FROM (
                  SELECT *, lag(to_state) OVER (PARTITION BY payment_id ORDER BY version) AS prev
                  FROM {t.payment_events})
                WHERE NOT (from_state <=> prev)
                   OR concat(coalesce(from_state, 'NEW'), '>', to_state) NOT IN ({move})"""))
    check("Q07", "every payment has its creation event and the state of its highest version",
          q(f"""SELECT p.payment_id, p.state, p.created_at FROM {t.payments} p
                LEFT JOIN (SELECT payment_id, max_by(to_state, version) AS last FROM {t.payment_events}
                           GROUP BY 1) e ON p.payment_id = e.payment_id
                WHERE p.created_at IS NULL OR NOT (p.state <=> e.last)"""))
    check("Q08", "every event time was read (no business date is missing)",
          q(f"SELECT event_id FROM {t.entries} WHERE business_date IS NULL UNION ALL "
            f"SELECT event_id FROM {t.payment_events} WHERE business_date IS NULL"))
    # Gold against silver: the same sums on both sides.
    check("Q09", "gold account movement totals equal silver, per day and account",
          q(f"""SELECT coalesce(g.business_date, s.business_date), coalesce(g.account_id, s.account_id), g.d, s.d, g.c, s.c
                FROM (SELECT business_date, account_id, debit_paise AS d, credit_paise AS c FROM {t.movement}) g
                FULL OUTER JOIN (SELECT business_date, account_id,
                                   sum(CASE side WHEN 'D' THEN amount_paise ELSE 0 END) AS d,
                                   sum(CASE side WHEN 'C' THEN amount_paise ELSE 0 END) AS c
                                 FROM {t.entries} GROUP BY 1, 2) s
                  ON g.business_date = s.business_date AND g.account_id = s.account_id
                WHERE NOT (g.d <=> s.d) OR NOT (g.c <=> s.c)"""))
    check("Q10", "gold money flow totals equal silver, per day and journal kind",
          q(f"""SELECT coalesce(g.business_date, s.business_date), coalesce(g.journal_kind, s.journal_kind), g.n, s.n
                FROM (SELECT business_date, journal_kind, journals AS n, debit_paise AS d FROM {t.flow}) g
                FULL OUTER JOIN (SELECT business_date, journal_kind, count(DISTINCT journal_id) AS n,
                                   sum(CASE side WHEN 'D' THEN amount_paise ELSE 0 END) AS d
                                 FROM {t.entries} GROUP BY 1, 2) s
                  ON g.business_date = s.business_date AND g.journal_kind <=> s.journal_kind
                WHERE NOT (g.n <=> s.n) OR NOT (g.d <=> s.d)"""))
    check("Q11", "gold daily payments equal silver payments, per creation day, type and state",
          q(f"""SELECT coalesce(g.business_date, s.business_date), coalesce(g.payment_type, s.payment_type),
                       coalesce(g.state, s.state), g.n, s.n
                FROM (SELECT business_date, payment_type, state, payments AS n, amount_paise AS a FROM {t.daily_payments}) g
                FULL OUTER JOIN (SELECT business_date, payment_type, state, count(*) AS n, sum(amount_paise) AS a
                                 FROM {t.payments} WHERE business_date IS NOT NULL GROUP BY 1, 2, 3) s
                  ON g.business_date = s.business_date AND g.payment_type = s.payment_type AND g.state = s.state
                WHERE NOT (g.n <=> s.n) OR NOT (g.a <=> s.a)"""))
    if t.bronze:  # The self-test has no bronze table.
        # Silver against bronze: nothing lost, nothing invented.
        check("Q12", "silver holds exactly the valid events bronze holds",
              q(f"""SELECT b.event_id, b.topic, s.event_id FROM
                      (SELECT DISTINCT event_id, topic FROM {t.bronze}) b
                    FULL OUTER JOIN (SELECT event_id, '{ENTRIES_TOPIC}' AS topic FROM {t.entries} UNION ALL
                                     SELECT event_id, '{PAYMENTS_TOPIC}' FROM {t.payment_events}) s
                      ON b.event_id = s.event_id AND b.topic = s.topic
                    WHERE b.event_id IS NULL OR s.event_id IS NULL"""))
        check("Q13", "no event_id arrived twice with different content",
              q(f"SELECT event_id, count(DISTINCT value) FROM {t.bronze} "  # value = its sha-256 here.
                "GROUP BY 1 HAVING count(DISTINCT value) > 1"))
    # Collect the results, with at most three examples each.
    results = []
    for cid, title, future in pending:
        bad = future.result()
        results.append({"id": cid, "title": title, "bad": len(bad), "examples": [str(list(r))[:200] for r in bad[:3]]})
    pool.shutdown()
    stats["rows"] = counts
    # The results are data too: save them.
    rows = [(run, r["id"], r["title"], r["bad"], json.dumps(r["examples"])) for r in results]
    (spark.createDataFrame(rows, "run STRING, check_id STRING, title STRING, bad BIGINT, examples STRING")
          .withColumn("checked_at", F.current_timestamp()).writeTo(real.quality).append())
    for df in cached:
        df.unpersist()
    return results


# ---------------------------------------------------------------------------------------------
# The catch-up run (called by bronze_job.py after bronze).
# ---------------------------------------------------------------------------------------------
def query_id(checkpoint: str = CHECKPOINT) -> str:
    """A stream's permanent id (silver's by default). Spark writes it to checkpoint/metadata before the
    first batch and keeps it across restarts, so "<query id>:<batch id>" names one batch forever."""
    lines = (Path(checkpoint) / "metadata").read_text().splitlines()
    return json.loads(next(line for line in lines if line.startswith("{")))["id"]


# One run of silver and gold.
def catch_up(spark: SparkSession, pause: Callable[[str, int, int, int, str], None], run: str) -> dict:
    """Streams every new bronze commit into silver and gold, then checks quality. Returns a summary."""
    t0 = time.time()
    create_tables(spark, PROD)

    # The same steps for every batch.
    def batch(df: DataFrame, batch_id: int) -> None:
        silver_batch(df, batch_id, PROD, f"{query_id()}:{batch_id}",
                     lambda point, b, n: pause(point, b, n, stats["batches"], CHECKPOINT))

    # Read what is new in bronze.
    stream = (spark.readStream.format("iceberg")
              # CAREFUL: bronze is append-only. If someone rewrote or deleted bronze rows, silver skips that
              # commit instead of failing; prove's P19/P21 then show exactly what is missing.
              .option("streaming-skip-delete-snapshots", "true")
              .option("streaming-skip-overwrite-snapshots", "true")
              .option("streaming-max-files-per-micro-batch", MAX_FILES)
              .load(PROD.bronze))
    query = (stream.writeStream.foreachBatch(batch)
             .option("checkpointLocation", CHECKPOINT)
             .trigger(availableNow=True)  # Catch up, then stop, like bronze.
             .start())
    query.awaitTermination()
    t1 = time.time()
    # At the end check everything.
    checks = quality(spark, PROD, run)
    return {**stats, "seconds_stream": round(t1 - t0, 1), "seconds_quality": round(time.time() - t1, 1),
            "quality": checks, "quality_passed": all(c["bad"] == 0 for c in checks),
            "rows": stats.get("rows", {})}  # Counted while the quality checks had the tables in memory.


# ---------------------------------------------------------------------------------------------
# Self-test: replay, duplicates, late and out-of-order events, and schema evolution, on scratch tables.
# ---------------------------------------------------------------------------------------------
def selftest(spark: SparkSession) -> int:
    """Feeds hand-made bronze batches through the SAME silver_batch() into scratch tables
    (namespace hawk.selftest), checks the results, then deletes the scratch tables. 0 = all passed."""
    t = Tables(bronze=None, entries="hawk.selftest.entries", payment_events="hawk.selftest.payment_events",
               payments="hawk.selftest.payments", movement="hawk.selftest.movement", flow="hawk.selftest.flow",
               daily_payments="hawk.selftest.daily_payments", quality="hawk.selftest.quality")
    # Start with empty test tables.
    for name in t.all():
        spark.sql(f"DROP TABLE IF EXISTS {name} PURGE")  # Leftovers of a crashed earlier self-test.
    create_tables(spark, t)
    today, yesterday = "2026-12-10T12:00:00+05:30", "2026-12-09T23:59:59.999999+05:30"  # Late = yesterday, IST.
    # Two accounts and small helpers that build events.
    A, B = "acc-a", "acc-b"
    offset = iter(range(10_000))

    def entry(eid, entry_id, journal, kind, acct, side, amount, seq, at, **extra):
        body = {"event_id": eid, "event_type": "ledger.entry.posted", "schema_version": 1, "occurred_at": at,
                "journal_id": journal, "journal_kind": kind, "entry_id": entry_id, "account_id": acct,
                "account_seq": seq, "side": side, "amount_paise": amount, **extra}
        return (ENTRIES_TOPIC, 0, next(offset), json.dumps(body).encode(), True)

    def pay(eid, pid, frm, to, version, at):
        body = {"event_id": eid, "event_type": "payment.state.changed", "schema_version": 1, "occurred_at": at,
                "payment_id": pid, "payment_type": "ON_US", "from_state": frm, "to_state": to, "version": version,
                "amount_paise": 500, "from_account": A, "to_account": B}
        return (PAYMENTS_TOPIC, 0, next(offset), json.dumps(body).encode(), True)

    def frame(rows):
        return spark.createDataFrame([(*r[:4], r[4], "selftest") for r in rows],
                                     "topic STRING, partition INT, offset BIGINT, value BINARY, valid BOOLEAN, "
                                     "ingest_batch STRING")

    no_pause = lambda *a: None  # noqa: E731
    # A normal payment: two entries.
    e1 = entry("e1", "n1", "j1", "ON_US", A, "D", 500, 1, today)
    e2 = entry("e2", "n2", "j1", "ON_US", B, "C", 500, 1, today)
    batch1 = [e1, e2, (*e1[:2], next(offset), *e1[3:]),  # e1 again at another offset (a Debezium resend)
              pay("p-v1", "P1", "PENDING", "POSTED", 1, today),  # Out of order: the move BEFORE the creation.
              (ENTRIES_TOPIC, 0, next(offset), b"not json", False)]  # Poison: bronze said invalid.
    late = [entry("e3", "n3", "j2", "DEPOSIT", A, "C", 900, 2, yesterday),  # Late: yesterday, after today.
            entry("e4", "n4", "j2", "DEPOSIT", "sys-1000", "D", 900, None, yesterday),
            pay("p-v0", "P1", None, "PENDING", 0, yesterday),  # The creation event, late.
            entry("e5", "n5", "j3", "ON_US", A, "D", 100, 3, today, currency="INR"),  # A NEW contract field.
            entry("e6", "n6", "j3", "ON_US", B, "C", 100, 2, today, currency="INR")]
    fails = []

    # Compares and remembers what does not fit.
    def expect(what, got, want):
        ok = got == want
        print(f"  {'ok  ' if ok else 'DIFF'} {what}: {got}" + ("" if ok else f" (expected {want})"))
        if not ok:
            fails.append(what)

    def rows(table, where="TRUE"):
        return spark.sql(f"SELECT * FROM {table} WHERE {where}").collect()

    # Batch 1: events in the wrong order, one of them twice.
    silver_batch(frame(batch1), 0, t, "selftest:0", no_pause)
    expect("batch 1: entries (a resend kept once, poison skipped)", len(rows(t.entries)), 2)
    expect("batch 1: P1 is POSTED although its creation event has not arrived", rows(t.payments)[0]["state"], "POSTED")
    expect("batch 1: P1 not in gold payments yet (no creation day known)", len(rows(t.daily_payments)), 0)
    # Count how often the table was written to.
    writes = f"SELECT count(*) FROM {t.entries}.snapshots WHERE summary['added-records'] > 0"
    wrote_before = spark.sql(writes).first()[0]
    silver_batch(frame(batch1), 0, t, "selftest:0", no_pause)  # The SAME batch again, as after a crash.
    expect("replay: entries unchanged", len(rows(t.entries)), 2)
    expect("replay: payment events unchanged", len(rows(t.payment_events)), 1)
    expect("replay: MERGE found every event already there", stats["entries_already_there"] >= 2, True)
    expect("replay: no new rows were written to silver entries", spark.sql(writes).first()[0], wrote_before)
    # Batch 2: a late event from yesterday, and a new field.
    silver_batch(frame(late), 1, t, "selftest:1", no_pause)
    gold = {(str(r["business_date"]), r["account_id"]): (r["debit_paise"], r["credit_paise"]) for r in rows(t.movement)}
    expect("late event: yesterday's gold row for A was built", gold.get(("2026-12-09", A)), (0, 900))
    expect("late event: today's gold row for A includes the new journal", gold.get(("2026-12-10", A)), (600, 0))
    p1 = rows(t.payments)[0]
    expect("out of order: P1 keeps its highest version's state", (p1["state"], p1["version"]), ("POSTED", 1))
    expect("late creation: P1 now counts on its creation day (yesterday, IST)", str(p1["business_date"]), "2026-12-09")
    dp = [(str(r["business_date"]), r["state"], r["payments"]) for r in rows(t.daily_payments)]
    expect("gold payments: P1 counted once, on yesterday", dp, [("2026-12-09", "POSTED", 1)])
    # The new column must be there, and empty for the old rows.
    expect("schema evolution: silver gained a currency column", "currency" in spark.table(t.entries).columns, True)
    cur = {r["event_id"]: r["currency"] for r in rows(t.entries)}
    expect("schema evolution: old rows read NULL, new rows INR", (cur["e1"], cur["e5"]), (None, "INR"))
    expect("schema evolution: payment events (no currency sent) left as they were",
           "currency" in spark.table(t.payment_events).columns, False)
    # All quality checks must pass on the test tables as well.
    bad = [c for c in quality(spark, t, "selftest") if c["bad"]]
    expect("quality checks on the self-test tables", [c["id"] for c in bad], [])
    # Tidy up the test tables.
    for name in t.all():
        spark.sql(f"DROP TABLE IF EXISTS {name} PURGE")
    print(f"SILVER SELFTEST {'PASSED' if not fails else 'FAILED'}: {len(fails)} problem(s)")
    return 1 if fails else 0
