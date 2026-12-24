"""export_gold.py - writes the gold table gold.daily_payments as one plain Parquet file (Phase 13).

Why not copy the Iceberg table itself: its metadata holds local file paths (file:///warehouse/...),
  which mean nothing in S3. This small copy can be read by anything.
"""

from dataclasses import asdict
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from hawk.prove.lakeread import read_silver_gold

# The columns and their types. Money is a whole number of paise (int64).
schema = pa.schema([("business_date", pa.date32()), ("payment_type", pa.string()), ("state", pa.string()),
                    ("payments", pa.int64()), ("amount_paise", pa.int64())])
# Where the file goes.
out = Path("data/gold/daily_payments/part-0.parquet")
out.parent.mkdir(parents=True, exist_ok=True)
# Read the totals from the lake.
rows = [asdict(r) for r in read_silver_gold()["gold_payments"]]
# Write them as Parquet: a compact file format, stored column by column.
pq.write_table(pa.Table.from_pylist(rows, schema=schema), out)
print(f"{len(rows)} gold rows -> {out}")
