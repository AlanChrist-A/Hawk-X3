"""lakeread.py - the judge reads the Iceberg lake tables BY HAND: no Spark, no Iceberg library (Phases 7-8).

What this file does:
  read_bronze()       every row of hawk.bronze.events and hawk.bronze.dlq as small records, plus the
                      snapshot ids it read and any damage it found in the files themselves.
  read_silver_gold()  Phase 8: every silver and gold table the same way, now or AT given snapshot ids
                      (time travel: re-read exactly what an old prove report saw).
Why by hand: the bronze job writes with Spark + Iceberg. If the judge read through the same engine, a
  bug there could hide from both. Iceberg is an OPEN format, so the judge follows its file trail
  itself. That trail is the best way to learn what Iceberg is:
    1. Catalog (Postgres DB iceberg_catalog, table iceberg_tables): table name -> its CURRENT metadata file.
    2. Metadata file (JSON): the schema, and every snapshot; "current-snapshot-id" says which is live.
    3. Snapshot -> its MANIFEST LIST (Avro): one row per manifest file.
    4. Manifest (Avro): one row per data file, with status ADDED / EXISTING / DELETED and a record count.
    5. Data files (Parquet): the rows. Live rows = every data file not marked DELETED.
  A commit is atomic because step 1 is ONE row update in Postgres: until it flips, readers still see
  the old metadata file, so a half-written batch is never visible.
CAREFUL: prove reads the catalog as hawk_audit (read-only). `hawk lake bronze` grants that access.
  Files are read from data/warehouse on the laptop; the paths inside Iceberg say /warehouse
  (the container's view), so host_path() swaps that prefix and refuses any other path.
Columns are matched by Iceberg FIELD ID, not by name (Phase 8): a column added by schema evolution is
  missing from older data files and reads as None there, exactly as Iceberg itself reads it.
Not supported, on purpose: delete files (Iceberg "merge-on-read"). Every Hawk table is copy-on-write
  (MERGE and gold rebuilds rewrite whole files), so finding one means someone changed a table in a way
  the judge cannot read; that stops prove (exit 2), loudly.
Safe to change: the addresses (environment variables below).
"""

from __future__ import annotations  # Modern type hints.

import hashlib  # Fingerprints of keys and values.
import json  # Metadata files are JSON.
import os  # Settings from environment variables.
from pathlib import Path

import fastavro  # Reads Avro (manifest list and manifests).
import psycopg  # Reads the catalog row.
import pyarrow.parquet as pq  # Reads Parquet data files.

from hawk.prove.snapshot import (BronzeRow, DlqRow, GoldFlow, GoldMovement, GoldPayments, SilverEntry,
                                 SilverPayment, SilverPaymentEvent)

# The lake's files on this computer.
ROOT = Path(__file__).resolve().parents[3]
# CHANGE ME: where the catalog and the files are. Defaults match compose.yaml on this laptop.
CATALOG_DSN = os.environ.get("AUDIT_CATALOG_DSN",
                             "postgresql://hawk_audit:audit_local_only@127.0.0.1:5442/iceberg_catalog")
WAREHOUSE = Path(os.environ.get("HAWK_WAREHOUSE", str(ROOT / "data" / "warehouse")))
CONTAINER_PREFIX = "/warehouse"  # What the Spark container calls the same folder.
DELETED = 2  # Manifest entry status: 0 EXISTING, 1 ADDED, 2 DELETED.


# Raised when the lake cannot be read.
class LakeUnreadable(RuntimeError):
    """The lake could not be read as a whole. prove turns this into SourceUnavailable (exit 2)."""


# A hash: two equal hashes mean equal bytes.
def fingerprint(b: bytes | None) -> str:
    """A short, exact fingerprint of some bytes. Comparing fingerprints = comparing the bytes."""
    return "none" if b is None else hashlib.sha256(b).hexdigest()


# The path inside Docker -> the path on this computer.
def host_path(uri: str) -> Path:
    """'file:/warehouse/bronze/...' or 'file:///warehouse/...' -> data/warehouse/bronze/... on the laptop."""
    path = uri.removeprefix("file:")
    path = "/" + path.lstrip("/")  # file:/x and file:///x both become /x.
    if not path.startswith(CONTAINER_PREFIX + "/"):
        raise LakeUnreadable(f"an Iceberg file is outside the warehouse: {uri}")
    return WAREHOUSE / path[len(CONTAINER_PREFIX) + 1:]


# Asks the catalog where the newest description of a table is.
def current_metadata(namespace: str, table: str) -> str | None:
    """Step 1: the catalog row. None = the table was never created."""
    try:
        with psycopg.connect(CATALOG_DSN, connect_timeout=5) as db:
            db.read_only = True  # CAREFUL: belt and braces; the login is read-only already.
            exists = db.execute("SELECT to_regclass('public.iceberg_tables')").fetchone()[0]
            if exists is None:
                return None  # Spark has never used this catalog.
            row = db.execute("SELECT metadata_location FROM iceberg_tables WHERE catalog_name = 'hawk' "
                             "AND table_namespace = %s AND table_name = %s", (namespace, table)).fetchone()
    except psycopg.Error as ex:
        raise LakeUnreadable(f"Iceberg catalog: {ex}. Run `uv run hawk lake bronze` once: it grants hawk_audit "
                             "read access.") from ex
    return row[0] if row else None


# The notes that belong to the newest snapshot.
def current_summary(namespace: str, table: str) -> dict:
    """The current snapshot's summary (Iceberg's note on each commit), e.g. which micro-batch wrote it.
    Empty dict = no snapshot yet. Used by the Spark kill test to see whether a batch already landed."""
    location = current_metadata(namespace, table)
    if location is None:
        return {}
    meta = json.loads(host_path(location).read_text(encoding="utf-8"))
    sid = meta.get("current-snapshot-id")
    snap = next((s for s in meta.get("snapshots", []) if s["snapshot-id"] == sid), None)
    return {**snap["summary"], "snapshot-id": sid} if snap else {}


# Finds one snapshot by its id.
def _snapshot(meta: dict, snapshot_id: int | None) -> dict | None:
    """The snapshot to read: the current one, or an older one (time travel). None = an empty table."""
    sid = meta.get("current-snapshot-id") if snapshot_id is None else snapshot_id
    if sid in (None, -1):
        return None
    snap = next((s for s in meta.get("snapshots", []) if s["snapshot-id"] == sid), None)
    if snap is None:  # Iceberg keeps every snapshot until someone runs "expire snapshots" (Hawk never does).
        raise LakeUnreadable(f"snapshot {sid} is not in the table's history (expired?)")
    return snap


# Column name -> number. Iceberg finds columns by number, so a renamed column still works.
def _ids(meta: dict, snap: dict | None) -> dict[str, int]:
    """Column name -> Iceberg field id, in the schema the snapshot was written with (or the current one)."""
    wanted = snap.get("schema-id", meta.get("current-schema-id")) if snap else meta.get("current-schema-id")
    schema = next((s for s in meta.get("schemas", []) if s.get("schema-id") == wanted), None)
    if schema is None:  # Very old format-1 metadata keeps one "schema" only.
        schema = meta["schema"]
    return {f["name"]: f["id"] for f in schema["fields"]}


# Reads one Parquet data file.
def _columns_by_id(path: Path) -> tuple[dict[int, list], int]:
    """Every column of one Parquet file, keyed by its Iceberg FIELD ID (stored in the file's metadata).
    Why ids, not names: Iceberg finds columns by id, so a renamed column still lines up, and a column
    added later (schema evolution) is simply absent from older files, never confused with another."""
    # CAREFUL: ParquetFile reads exactly this file. pq.read_table would also guess "hive" partition
    # columns from the folder name (business_date=.../), adding a column with no field id.
    table = pq.ParquetFile(path).read()
    out = {}
    for i, f in enumerate(table.schema):
        fid = (f.metadata or {}).get(b"PARQUET:field_id")
        if fid is None:
            raise LakeUnreadable(f"{path}: column {f.name} has no Iceberg field id")
        out[int(fid)] = table.column(i).to_pylist()
    return out, table.num_rows


# Reads a whole table without Spark: description -> list of lists -> lists -> data files.
def read_table(namespace: str, table: str, columns: list[str], snapshot_id: int | None = None) -> dict:
    """Steps 1-5 for one table. Returns {"rows": [dicts], "snapshot": id or None, "problems": [...],
    "columns": [the table's column names in that snapshot's schema]}.
    snapshot_id = None reads the current state; a number reads that past snapshot (time travel).
    A requested column the schema does not have (yet) reads as None, like Iceberg itself does."""
    empty = {"rows": [], "snapshot": None, "problems": [], "columns": []}
    location = current_metadata(namespace, table)
    if location is None:
        return empty
    try:
        meta = json.loads(host_path(location).read_text(encoding="utf-8"))  # Step 2.
        snap = _snapshot(meta, snapshot_id)
        ids = _ids(meta, snap)
        if snap is None:
            return {**empty, "columns": list(ids)}  # Created, but nothing written yet.
        # Collect the data files that belong to this snapshot.
        files: list[tuple[str, int]] = []
        with open(host_path(snap["manifest-list"]), "rb") as f:  # Step 3.
            manifests = list(fastavro.reader(f))
        for m in manifests:
            if m.get("content", 0) != 0:
                raise LakeUnreadable(f"{namespace}.{table} has delete files (merge-on-read); Hawk's tables are "
                                     "copy-on-write, so someone changed this table in a way the judge cannot read")
            with open(host_path(m["manifest_path"]), "rb") as f:  # Step 4.
                for entry in fastavro.reader(f):
                    if entry["status"] == DELETED:
                        continue  # Replaced by a later commit (e.g. MERGE or a gold rebuild rewrote the file).
                    data = entry["data_file"]
                    if data.get("content", 0) != 0:
                        raise LakeUnreadable(f"{namespace}.{table} has a delete file: {data['file_path']}")
                    files.append((data["file_path"], data["record_count"]))
        # Read them. The number of rows must be what the list says.
        rows, problems = [], []
        for path, expected in files:  # Step 5.
            by_id, n = _columns_by_id(host_path(path))
            if n != expected:  # The manifest's count is a free cross-check of the file.
                problems.append(f"{namespace}.{table}: {path} holds {n} rows, its manifest says {expected}")
            # A file from before a new column has no values for it: use None.
            cols = {c: by_id.get(ids[c], [None] * n) if c in ids else [None] * n for c in columns}
            if cols:
                rows.extend(dict(zip(cols, values)) for values in zip(*cols.values()))
    except (OSError, KeyError, StopIteration, ValueError) as ex:
        raise LakeUnreadable(f"{namespace}.{table}: {ex!r}") from ex
    return {"rows": rows, "snapshot": snap["snapshot-id"], "problems": problems, "columns": list(ids)}


# Reads bronze and the quarantine.
def read_bronze() -> dict:
    """Both bronze tables as the judge's records."""
    cols = ["topic", "partition", "offset", "key", "value", "valid", "reject_reason"]
    ev = read_table("bronze", "events", cols)
    dq = read_table("bronze", "dlq", ["topic", "partition", "offset", "value", "reject_reason"])
    bronze = [BronzeRow(r["topic"], r["partition"], r["offset"], fingerprint(r["key"]), fingerprint(r["value"]),
                        r["valid"], r["reject_reason"]) for r in ev["rows"]]
    dlq = [DlqRow(r["topic"], r["partition"], r["offset"], fingerprint(r["value"]), r["reject_reason"]) for r in dq["rows"]]
    return {"bronze": bronze, "dlq": dlq, "bronze_snapshot": ev["snapshot"], "dlq_snapshot": dq["snapshot"],
            "problems": ev["problems"] + dq["problems"]}


# Phase 8: silver and gold. (namespace, table) -> the columns the judge needs.
SILVER_GOLD = {
    "silver.entries": ["event_id", "entry_id", "journal_id", "journal_kind", "payment_id", "account_id", "account_seq",
                       "side", "amount_paise", "balance_after", "occurred_at", "business_date", "currency"],
    "silver.payment_events": ["event_id", "payment_id", "to_state", "version", "currency"],
    "silver.payments": ["payment_id", "payment_type", "state", "version", "amount_paise", "from_account", "to_account",
                        "rrn", "created_at", "business_date"],
    "gold.daily_account_movement": ["business_date", "account_id", "debit_paise", "credit_paise", "entries"],
    "gold.daily_money_flow": ["business_date", "journal_kind", "journals", "entries", "debit_paise", "credit_paise"],
    "gold.daily_payments": ["business_date", "payment_type", "state", "payments", "amount_paise"],
}


# Reads silver and gold, now or at an older snapshot.
def read_silver_gold(snapshot_ids: dict[str, int | None] | None = None) -> dict:
    """Every silver and gold table as the judge's records. snapshot_ids (e.g. from an old prove report,
    keyed "silver.entries") reads those exact snapshots instead of the current ones: time travel."""
    out: dict = {"problems": [], "snapshots": {}, "columns": {}}
    for name, cols in SILVER_GOLD.items():
        ns, table = name.split(".")
        sid = (snapshot_ids or {}).get(name)
        if snapshot_ids is not None and sid is None:
            got = {"rows": [], "snapshot": None, "problems": [], "columns": []}  # The table was empty back then.
        else:
            got = read_table(ns, table, cols, sid)
        out["problems"] += got["problems"]
        out["snapshots"][name] = got["snapshot"]
        out["columns"][name] = got["columns"]
        out[name] = got["rows"]
    # Turn the rows into typed objects.
    out["silver_entries"] = [SilverEntry(**r) for r in out.pop("silver.entries")]
    out["silver_payment_events"] = [SilverPaymentEvent(**r) for r in out.pop("silver.payment_events")]
    out["silver_payments"] = [SilverPayment(**r) for r in out.pop("silver.payments")]
    out["gold_movement"] = [GoldMovement(**r) for r in out.pop("gold.daily_account_movement")]
    out["gold_flow"] = [GoldFlow(**r) for r in out.pop("gold.daily_money_flow")]
    out["gold_payments"] = [GoldPayments(**r) for r in out.pop("gold.daily_payments")]
    return out
