"""bronze_job.py - Phases 7-8: the lakehouse catch-up run. Kafka -> BRONZE here, then silver and gold
(silver_gold.py), in ONE Spark run so Spark's start-up (about a minute) is paid once.

What this file does (runs INSIDE the Spark container, see the spark-lake service in compose.yaml):
  1. Reads both ledger topics from Kafka (hawk.ledger.entries.v1 and hawk.ledger.payments.v1).
  2. Uses Trigger.AvailableNow: catch up on every message that exists now, in micro-batches of at most
     MAX_OFFSETS messages, commit, and EXIT. It does not sit in memory all day (ARCHITECTURE 11.3).
  3. For each micro-batch (write_batch):
       a. checks every message against the event contracts (schemas/events/*.json), in Spark SQL;
       b. appends ALL messages, good and bad, unchanged, to hawk.bronze.events, one Iceberg commit;
       c. appends the bad ("poison") ones again to hawk.bronze.dlq with the reason, one more commit.
  4. Phase 8: unless HAWK_LAKE_LAYERS=bronze, runs silver_gold.catch_up() (bronze -> silver -> gold,
     then the data quality checks).
  5. Prints one line "LAKE_SUMMARY {...}" that the host runner (runner.py) reads.
Why a poison message is KEPT in bronze as well: bronze is the raw record of Kafka. "Every Kafka message
  is in bronze exactly once" is then a simple, exact proof (prove's P19). The DLQ is the list of
  messages silver (Phase 8) must skip, each with its reason (prove's P20). The stream never stops
  for a poison message: one bad event must not block every good event behind it.
How a crash never loses or doubles a message (the heart of Phase 7):
  - Spark writes the batch's offset range to checkpoint/offsets/<N> BEFORE it runs batch N, and
    writes checkpoint/commits/<N> only AFTER write_batch returns. Killed in between? On restart
    Spark runs batch N again with EXACTLY the same offsets.
  - So write_batch can run twice for one batch. Each Iceberg commit carries the snapshot property
    hawk.ingest-batch = "<query id>:<batch id>". Before writing, the job looks for that tag in the
    table's current history. Found = this batch already landed before the crash, so skip it.
    (Iceberg's own streaming sink does the same trick inside; here it is written out so you can see it.)
  - An Iceberg commit is atomic: a kill DURING a commit leaves the old snapshot, never half a batch.
Modes:
  (no argument)   the catch-up run described above
  --selftest      checks the Spark SQL validator against tests/lake/contract_cases.json, then runs the
                  silver/gold self-test on scratch tables (replay, late events, schema evolution)
Test-only crash points (like the ledger's CrashPoints.java): HAWK_BRONZE_PAUSE=before_bronze |
  after_bronze | after_dlq (bronze) or after_silver_entries | mid_gold (silver/gold, Phase 8) makes the
  Nth non-empty batch of that layer (HAWK_BRONZE_PAUSE_NTH, default 1) write /lake/pause.json and then
  sleep, so a test can `docker kill` it at exactly that point.
Safe to change: MAX_OFFSETS (CHANGE ME). CAREFUL: never delete the checkpoint folder and keep the
  tables (or the reverse). They must be wiped together, as `hawk chaos` does.
"""

from __future__ import annotations  # Modern type hints.

import base64  # Raw-byte self-test cases.
import json  # Schema files, self-test cases, the pause marker and the summary line.
import os  # Settings from environment variables.
import sys  # Exit codes.
import time  # The pause hook sleeps.
from pathlib import Path  # Files inside the container.

from pyspark.sql import DataFrame, SparkSession  # Spark's entry point and table type.
from pyspark.sql import functions as F  # Column helpers.

import silver_gold  # Phase 8: the next layers. Same folder (Python puts the job's folder on the import path).

# ---- Settings. CHANGE ME through environment variables (compose.yaml sets the defaults).
KAFKA = os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092")  # Kafka's INTERNAL door (inside the Docker network).
TOPICS = ["hawk.ledger.entries.v1", "hawk.ledger.payments.v1"]  # The two topics Debezium writes.
TOPIC_SCHEMA = {"hawk.ledger.entries.v1": "ledger.entry.posted.v1.json",  # Topic -> its event contract.
                "hawk.ledger.payments.v1": "payment.state.changed.v1.json"}
SCHEMAS = Path("/work/schemas/events")  # Mounted read-only from the repository.
CASES = Path("/work/tests/lake/contract_cases.json")  # For --selftest.
CHECKPOINT = os.environ.get("HAWK_BRONZE_CHECKPOINT", "/lake/checkpoints/bronze")  # Spark's saved Kafka position.
MAX_OFFSETS = int(os.environ.get("HAWK_BRONZE_MAX_OFFSETS", "2000"))  # CHANGE ME: messages per micro-batch.
PAUSE_AT = os.environ.get("HAWK_BRONZE_PAUSE", "")  # Test-only crash point (see the top of the file).
PAUSE_NTH = int(os.environ.get("HAWK_BRONZE_PAUSE_NTH", "1"))  # Which non-empty batch pauses.
PAUSE_FILE = Path("/lake/pause.json")  # The marker the test waits for.
LAYERS = os.environ.get("HAWK_LAKE_LAYERS", "all")  # CHANGE ME: "bronze" = stop after bronze (Phase 7 only).
BRONZE, DLQ = "hawk.bronze.events", "hawk.bronze.dlq"  # catalog.namespace.table
TAG = "hawk.ingest-batch"  # The snapshot property that makes a replayed batch harmless.
INTEGRAL = "('TINYINT', 'SMALLINT', 'INT', 'BIGINT')"  # VARIANT type names of a whole number that fits in 64 bits.

stats = {"batches": 0, "messages": 0, "poison": 0, "replayed_batches_skipped": 0, "dlq_replays_skipped": 0}


# Starts Spark with Iceberg and a small amount of memory.
def spark_session() -> SparkSession:
    """Spark with the Iceberg catalog "hawk" (JDBC catalog in Postgres, files in /warehouse), as in Phase 0."""
    s = (
        SparkSession.builder.appName("hawk-bronze")
        .config("spark.sql.extensions", "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions")
        .config("spark.sql.catalog.hawk", "org.apache.iceberg.spark.SparkCatalog")
        .config("spark.sql.catalog.hawk.type", "jdbc")
        .config("spark.sql.catalog.hawk.uri", "jdbc:postgresql://postgres:5432/iceberg_catalog")
        .config("spark.sql.catalog.hawk.jdbc.user", "hawk")
        .config("spark.sql.catalog.hawk.jdbc.password", "hawk_local_only")  # CAREFUL: local-only practice password.
        .config("spark.sql.catalog.hawk.jdbc.schema-version", "V1")
        .config("spark.sql.catalog.hawk.warehouse", "file:///warehouse")
        # CAREFUL: no catalog cache. Each batch must see the table as it is NOW, or the replay check
        # below could miss a commit that just landed.
        .config("spark.sql.catalog.hawk.cache-enabled", "false")
        .config("spark.sql.shuffle.partitions", "2")  # Tiny data, tiny laptop: 200 shuffle tasks would be waste.
        .config("spark.ui.enabled", "false")  # No web UI: a run lasts a minute and nobody watches it.
        # CAREFUL: timestamps are instants; UTC here, and silver turns them into India business dates itself.
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )
    s.sparkContext.setLogLevel("WARN")
    return s


# ---------------------------------------------------------------------------------------------
# The validator, in Spark SQL. Written separately from the judge's Python one (prove/contract.py);
# tests/lake/contract_cases.json is where the two must agree. Uses Spark 4's VARIANT type: parse the
# JSON once, then ask each field's real JSON type (schema_of_variant) without guessing from text.
# ---------------------------------------------------------------------------------------------
def field(name: str) -> str:
    """SQL for one top-level field as a VARIANT. SQL NULL = missing; a VARIANT null = JSON null."""
    return f"variant_get(v, '$.{name}', 'variant')"


# Turns one rule of the contract into an SQL condition.
def follows_sql(x: str, rule: dict) -> str:
    """SQL that is TRUE when a present value x follows its schema rule (type, const, enum, minimum)."""
    t = f"schema_of_variant({x})"  # e.g. 'STRING', 'BIGINT', 'DECIMAL(2,1)', 'OBJECT<...>', 'VOID' for null.
    whole = f"{t} IN {INTEGRAL}"
    conds = []
    # Which type? A field may allow several.
    if "type" in rule:
        words = rule["type"] if isinstance(rule["type"], list) else [rule["type"]]
        sql = {"string": f"{t} = 'STRING'", "integer": whole, "null": f"is_variant_null({x})"}
        conds.append("(" + " OR ".join(sql[w] for w in words) + ")")
    # Exactly this value.
    if "const" in rule:
        c = rule["const"]
        if isinstance(c, str):
            conds.append(f"({t} = 'STRING' AND try_variant_get({x}, '$', 'string') = '{c}')")
        else:  # The only whole-number const is schema_version 1.
            conds.append(f"({whole} AND try_variant_get({x}, '$', 'bigint') = {int(c)})")
    # One value from a list.
    if "enum" in rule:
        allowed = ", ".join(f"'{e}'" for e in rule["enum"])
        conds.append(f"({t} = 'STRING' AND try_variant_get({x}, '$', 'string') IN ({allowed}))")
    # Not smaller than this.
    if "minimum" in rule:
        conds.append(f"({whole} AND try_variant_get({x}, '$', 'bigint') >= {int(rule['minimum'])})")
    # A rule we do not understand must stop the job. Silently ignoring it would be dangerous.
    unknown = set(rule) - {"type", "const", "enum", "minimum", "description"}
    if unknown:  # CAREFUL: never pretend to enforce a rule we do not check.
        raise ValueError(f"bronze_job.py does not check the schema words {sorted(unknown)}")
    return " AND ".join(conds) or "TRUE"


# One big CASE: the first thing that is wrong becomes the reason.
def topic_reason_sql(schema: dict) -> str:
    """CASE ... END giving this topic's first problem, in the same order as the judge's validator."""
    props = schema["properties"]
    whens = [f"WHEN NOT coalesce({follows_sql(field('event_type'), props['event_type'])}, false) THEN 'WRONG_TYPE'"]
    # Required fields that are missing.
    for name in schema["required"]:
        whens.append(f"WHEN {field(name)} IS NULL OR is_variant_null({field(name)}) THEN 'MISSING:{name}'")
    # Fields with a wrong type.
    for name, rule in props.items():
        whens.append(f"WHEN {field(name)} IS NOT NULL AND NOT coalesce({follows_sql(field(name), rule)}, false) "
                     f"THEN 'BAD:{name}'")
    return "CASE " + " ".join(whens) + " ELSE NULL END"


# The complete rule for both topics.
def reason_sql() -> str:
    """The whole reject_reason expression. NULL = a good event."""
    by_topic = " ".join(
        f"WHEN topic = '{topic}' THEN {topic_reason_sql(json.loads((SCHEMAS / name).read_text()))}"
        for topic, name in TOPIC_SCHEMA.items())
    return ("CASE "
            "WHEN value IS NULL THEN 'NOT_JSON' "  # A Kafka message with no value.
            "WHEN NOT is_valid_utf8(CAST(value AS STRING)) THEN 'NOT_JSON' "  # Bytes that are not text.
            "WHEN v IS NULL THEN 'NOT_JSON' "  # try_parse_json gave up: not strict JSON.
            "WHEN NOT startswith(schema_of_variant(v), 'OBJECT') THEN 'NOT_OBJECT' "
            f"{by_topic} ELSE 'WRONG_TYPE' END")


# Adds the columns "valid" and "reject_reason".
def classify(df: DataFrame) -> DataFrame:
    """Adds v (the parsed JSON), reject_reason, event_id and event_type to rows that have topic and value."""
    return (df.withColumn("v", F.expr("try_parse_json(CAST(value AS STRING))"))  # NULL when not strict JSON.
              .withColumn("reject_reason", F.expr(reason_sql()))
              # Handy copies for people and for silver. Only trusted when reject_reason is NULL.
              .withColumn("event_id", F.expr("try_variant_get(v, '$.event_id', 'string')"))
              .withColumn("event_type", F.expr("try_variant_get(v, '$.event_type', 'string')")))


# ---------------------------------------------------------------------------------------------
# The tables, and the "has this batch already landed?" check.
# ---------------------------------------------------------------------------------------------
def create_tables(spark: SparkSession) -> None:
    """Creates the bronze namespace and both tables once. Format v2, partitioned by topic."""
    spark.sql("CREATE NAMESPACE IF NOT EXISTS hawk.bronze")
    # Bronze: every message exactly as it came, good or bad.
    spark.sql(f"""CREATE TABLE IF NOT EXISTS {BRONZE} (
        topic STRING, `partition` INT, `offset` BIGINT,        -- Where the message sits in Kafka: its identity.
        kafka_timestamp TIMESTAMP,                              -- When Kafka stored it.
        key BINARY, value BINARY,                               -- The message exactly as Kafka holds it.
        headers ARRAY<STRUCT<key: STRING, value: BINARY>>,      -- Debezium puts eventType here.
        event_id STRING, event_type STRING,                     -- Read from the value (NULL if it is not JSON).
        valid BOOLEAN, reject_reason STRING,                    -- The contract verdict (NULL reason = good).
        ingest_batch STRING, ingested_at TIMESTAMP              -- Which micro-batch wrote it, and when.
    ) USING iceberg PARTITIONED BY (topic) TBLPROPERTIES ('format-version' = '2')""")
    # DLQ = dead letter queue: the quarantine for broken messages.
    spark.sql(f"""CREATE TABLE IF NOT EXISTS {DLQ} (
        topic STRING, `partition` INT, `offset` BIGINT, key BINARY, value BINARY,
        reject_reason STRING, ingest_batch STRING, quarantined_at TIMESTAMP
    ) USING iceberg TBLPROPERTIES ('format-version' = '2')""")


# Is this batch in the table already? Its tag is stored in the table's own history.
def already_landed(spark: SparkSession, table: str, tag: str) -> bool:
    """True if a commit tagged with this batch is in the table's CURRENT history (a rollback removes it)."""
    return spark.sql(f"""
        SELECT count(*) FROM {table}.snapshots s JOIN {table}.history h ON s.snapshot_id = h.snapshot_id
        WHERE h.is_current_ancestor AND s.summary['{TAG}'] = '{tag}'""").first()[0] > 0


# Only for tests: stop here and wait to be killed.
def maybe_pause(point: str, batch_id: int, n_rows: int, nth: int | None = None, checkpoint: str = CHECKPOINT) -> None:
    """Test-only crash point: stop here so a test can kill the container at exactly this moment.
    nth = which non-empty batch of ITS layer this is (bronze counts its own; silver passes its count)."""
    if PAUSE_AT == point and (stats["batches"] if nth is None else nth) == PAUSE_NTH:
        PAUSE_FILE.write_text(json.dumps({"point": point, "batch_id": batch_id, "rows": n_rows,
                                          "query_id": silver_gold.query_id(checkpoint), "at": time.time()}))
        print(f"PAUSED at {point} in batch {batch_id} ({n_rows} rows); waiting to be killed", flush=True)
        time.sleep(3600)  # CAREFUL: test hook only. Nothing sets HAWK_BRONZE_PAUSE in normal runs.


# Handles one batch. CAREFUL: it may run twice after a crash, so each step first asks "did I do this already?".
def write_batch(df: DataFrame, batch_id: int) -> None:
    """One micro-batch: everything to bronze, poison also to the DLQ. Safe to run twice for one batch."""
    spark = df.sparkSession
    t0 = time.time()
    rows = classify(df.withColumnRenamed("timestamp", "kafka_timestamp")).persist()  # Used for both tables.
    # One pass over the batch gives both numbers (each count() would read Kafka and classify again).
    counted = rows.agg(F.count("*").alias("n"), F.count("reject_reason").alias("bad")).first()
    # How many messages, and how many of them broken.
    n, n_bad = counted["n"], counted["bad"]
    if n == 0:
        rows.unpersist()
        return  # Nothing new. No empty commits.
    stats["batches"] += 1
    # The name of this batch, the same after a restart.
    tag = f"{silver_gold.query_id(CHECKPOINT)}:{batch_id}"
    maybe_pause("before_bronze", batch_id, n)
    t1 = time.time()
    # Step 1: write bronze, unless that is done.
    if already_landed(spark, BRONZE, tag):
        stats["replayed_batches_skipped"] += 1  # The crash came after this commit: do not write it twice.
    else:
        (rows.select("topic", "partition", "offset", "kafka_timestamp", "key", "value", "headers", "event_id",
                     "event_type", F.col("reject_reason").isNull().alias("valid"), "reject_reason",
                     F.lit(tag).alias("ingest_batch"), F.current_timestamp().alias("ingested_at"))
             .writeTo(BRONZE).option(f"snapshot-property.{TAG}", tag).append())  # ONE atomic commit.
    maybe_pause("after_bronze", batch_id, n)
    t2 = time.time()
    # Step 2: the broken ones also go into quarantine.
    bad = rows.where("reject_reason IS NOT NULL")
    if n_bad and already_landed(spark, DLQ, tag):
        stats["dlq_replays_skipped"] += 1
    elif n_bad:
        (bad.select("topic", "partition", "offset", "key", "value", "reject_reason",
                    F.lit(tag).alias("ingest_batch"), F.current_timestamp().alias("quarantined_at"))
            .writeTo(DLQ).option(f"snapshot-property.{TAG}", tag).append())
    maybe_pause("after_dlq", batch_id, n)
    # Count for the summary.
    stats["messages"] += n
    stats["poison"] += n_bad
    rows.unpersist()
    print(f"batch {batch_id}: {n} messages, {n_bad} poison  (read {t1 - t0:.1f} s, bronze {t2 - t1:.1f} s, "
          f"dlq {time.time() - t2:.1f} s)", flush=True)


# One complete run: bronze first, then silver and gold.
def catch_up(spark: SparkSession) -> int:
    """Reads every new Kafka message into bronze, then stops. Returns the exit code."""
    t0 = time.time()
    create_tables(spark)
    print(f"tables ready in {time.time() - t0:.1f} s", flush=True)
    # Read Kafka from where the last run stopped.
    stream = (
        spark.readStream.format("kafka")
        .option("kafka.bootstrap.servers", KAFKA)
        .option("subscribe", ",".join(TOPICS))
        .option("startingOffsets", "earliest")  # First run: from the very first message.
        .option("maxOffsetsPerTrigger", MAX_OFFSETS)  # Split a big backlog into several micro-batches.
        .option("includeHeaders", "true")  # Keep Debezium's headers: bronze holds the message unchanged.
        # CAREFUL: if Kafka has deleted messages we never read (retention), STOP loudly. Never skip silently.
        .option("failOnDataLoss", "true")
        # CAREFUL: never let this reader create a topic. Debezium creates them with 3 partitions;
        # an auto-created topic would get Kafka's default of 1.
        .option("kafka.allow.auto.create.topics", "false")
        .load()
    )
    # foreachBatch gives each batch to write_batch. The checkpoint remembers how far we are.
    query = (stream.writeStream.foreachBatch(write_batch)
             .option("checkpointLocation", CHECKPOINT)
             .trigger(availableNow=True)  # Catch up, then stop (ARCHITECTURE 11.3).
             .start())
    query.awaitTermination()
    # Numbers for the summary.
    stats["bronze_seconds"] = round(time.time() - t0, 1)
    stats["bronze_rows"] = spark.table(BRONZE).count()
    stats["dlq_rows"] = spark.table(DLQ).count()
    tables = [BRONZE, DLQ]
    if LAYERS != "bronze":  # Phase 8: bronze -> silver -> gold -> quality checks.
        run = f"{silver_gold.query_id(CHECKPOINT)}@{time.strftime('%Y%m%dT%H%M%S')}"
        stats["silver"] = silver_gold.catch_up(spark, maybe_pause, run)
        tables += silver_gold.PROD.all()
    # The snapshot ids: with them this exact state can be read again later.
    snaps = {t: spark.sql(f"SELECT snapshot_id FROM {t}.history WHERE is_current_ancestor "
                          f"ORDER BY made_current_at DESC LIMIT 1").first() for t in tables}
    stats["snapshot_ids"] = {t: (r[0] if r else None) for t, r in snaps.items()}
    print("LAKE_SUMMARY " + json.dumps(stats, default=str), flush=True)
    return 0


# Checks the SQL rules against the shared list of good and broken events.
def selftest(spark: SparkSession) -> int:
    """Runs the Spark SQL validator on every agreed case. 0 = all agree, 1 = a disagreement."""
    cases = json.loads(CASES.read_text())["cases"]
    data = []
    for c in cases:
        raw = base64.b64decode(c["value_b64"]) if "value_b64" in c else (
            None if c["value"] is None else c["value"].encode("utf-8"))
        data.append((c["name"], c["topic"], bytearray(raw) if raw is not None else None, c["expect"]))
    df = spark.createDataFrame(data, "name STRING, topic STRING, value BINARY, expect STRING")
    wrong = 0
    # Compare each answer with the expected one.
    for r in classify(df).select("name", "expect", "reject_reason").collect():
        ok = r["expect"] == r["reject_reason"]
        wrong += not ok
        print(f"  {'ok  ' if ok else 'DIFF'} {r['name']}: expected {r['expect']}, Spark says {r['reject_reason']}")
    print(f"SELFTEST {'PASSED' if wrong == 0 else 'FAILED'}: {len(cases) - wrong} of {len(cases)} cases agree")
    silver = silver_gold.selftest(spark)  # Phase 8: replay, late events, out of order, schema evolution.
    return 1 if wrong or silver else 0


if __name__ == "__main__":
    session = spark_session()
    code = selftest(session) if "--selftest" in sys.argv else catch_up(session)
    session.stop()
    sys.exit(code)
