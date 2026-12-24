"""iceberg_smoke.py - Phase 0 check that Spark can write and read one Iceberg table.

What this file does:
    Starts Spark, connects it to an Iceberg catalog stored in Postgres, appends
    1,000 rows to a test table, reads them back, checks the totals and lists the
    table's snapshots (Iceberg's saved versions).
Why it exists:
    Phase 0 must prove the chosen Spark + Iceberg versions work together before
    the real lakehouse is built in Phase 7.
Who uses it:
    The spark-iceberg-smoke service in compose.yaml runs it inside the Spark container:
    docker compose --env-file versions.env --profile lake run --rm spark-iceberg-smoke
What it uses:
    PySpark, the Iceberg Spark runtime jar and the Postgres JDBC driver (downloaded
    by spark-submit --packages, versions pinned in versions.env).
Safe to change:
    ROWS and the table name. Data files appear in data/warehouse on your laptop.
"""

import sys  # Exit code: 0 = pass, 1 = fail.
from datetime import datetime, timezone  # Builds a unique run ID.

from pyspark.sql import SparkSession  # The entry point to Spark.
from pyspark.sql import functions as F  # Column helpers like F.col, F.lit and F.sum.

ROWS = 1_000  # CHANGE ME: rows to write. More rows = slower, more memory.
TABLE = "hawk.phase0.smoke"  # catalog.namespace.table. "hawk" is the catalog name set below.

# Start Spark.
spark = (
    SparkSession.builder.appName("hawk-phase0-iceberg-smoke")  # Name shown in Spark logs.
    # Adds Iceberg's extra SQL commands (like MERGE INTO) to Spark.
    .config("spark.sql.extensions", "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions")
    .config("spark.sql.catalog.hawk", "org.apache.iceberg.spark.SparkCatalog")  # Register a catalog named "hawk".
    .config("spark.sql.catalog.hawk.type", "jdbc")  # Keep the catalog (table list) in a database over JDBC.
    .config("spark.sql.catalog.hawk.uri", "jdbc:postgresql://postgres:5432/iceberg_catalog")  # That database.
    .config("spark.sql.catalog.hawk.jdbc.user", "hawk")  # Database user.
    .config("spark.sql.catalog.hawk.jdbc.password", "hawk_local_only")  # CAREFUL: local-only practice password.
    .config("spark.sql.catalog.hawk.jdbc.schema-version", "V1")  # Newer catalog layout that also supports views.
    .config("spark.sql.catalog.hawk.warehouse", "file:///warehouse")  # Where data files go (bind-mounted folder).
    .getOrCreate()  # Start Spark (or reuse one that is already running).
)
spark.sparkContext.setLogLevel("WARN")  # Hide Spark's very chatty INFO logs.

run_id = datetime.now(timezone.utc).strftime("spark-%Y%m%d-%H%M%S")  # Unique ID for this run's rows.
expected_total = 100 * ROWS * (ROWS + 1) // 2  # Amounts are id*100 paise, so the sum is 100 * (1 + 2 + ... + ROWS).

spark.sql("CREATE NAMESPACE IF NOT EXISTS hawk.phase0")  # Namespace = a folder for tables, like a schema.
# Create the table once. "USING iceberg" makes it an Iceberg table, not plain files.
spark.sql("CREATE TABLE IF NOT EXISTS hawk.phase0.smoke (id BIGINT, amount_paise BIGINT, run_id STRING) USING iceberg")

df = spark.range(1, ROWS + 1).select(  # spark.range makes ids 1..ROWS without reading any file.
    F.col("id"),  # Row ID.
    (F.col("id") * 100).alias("amount_paise"),  # A predictable amount, so we know the right total.
    F.lit(run_id).alias("run_id"),  # Tag every row with this run.
)
df.writeTo(TABLE).append()  # Append = one atomic Iceberg commit = one new snapshot.

# Read the table back and add everything up.
result = (
    spark.table(TABLE)  # Read the Iceberg table back.
    .where(F.col("run_id") == run_id)  # Only this run's rows (older runs stay in the table).
    .agg(F.count("*").alias("n"), F.sum("amount_paise").alias("total"))  # Row count and money total.
    .first()  # Bring the single result row to Python.
)
snapshots = spark.table(TABLE + ".snapshots").orderBy("committed_at").collect()  # Iceberg's version history.

# Print the numbers and the verdict.
print(f"Run ID: {run_id}")
print(f"Rows read back: {result['n']} (expected {ROWS})")
print(f"Total paise: {result['total']} (expected {expected_total})")
print(f"Snapshots in table history: {len(snapshots)}; latest = {snapshots[-1]['snapshot_id']}")

passed = result["n"] == ROWS and result["total"] == expected_total  # Both must match exactly.
print("PASS: Spark wrote and read an Iceberg table" if passed else "FAIL: Iceberg totals do not match")
spark.stop()  # Shut Spark down cleanly.
sys.exit(0 if passed else 1)  # Report pass or fail to Docker.
