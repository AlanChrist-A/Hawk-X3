"""sources.py - takes the picture `hawk prove` judges: Postgres, the switch's log, and Kafka.

What this file does:
  load_postgres()  reads every ledger and recon table in ONE read-only, REPEATABLE READ
                   transaction, so all tables come from the same instant (no half-finished
                   payment can appear in one table and not another).
  load_switch()    reads the network's log from the switch (GET /sim/admin/truth).
  load_kafka()     reads BOTH Hawk topics from the very first message to the current end, with a
                   throwaway consumer that never commits (so it changes nothing for anyone).
  load_lake()      Phases 7-8: reads the Iceberg bronze, DLQ, silver and gold tables from their files (lakeread.py).
  take()           all of them, into one Snapshot.
Why the order Postgres -> switch -> Kafka -> bronze: Kafka can only be AHEAD of the Postgres picture (an
  event is published after its row commits). Events newer than the picture are recognised by
  asking the live outbox about them and are left out, so a busy system cannot cause a false
  "invented event". Bronze is read LAST for the same reason: it can only lag Kafka, never lead it
  (rows newer than the Kafka read are recognised by their offset and left out).
Poison (Phase 7): every Kafka message is judged by contract.py. A good event becomes a KafkaEvent
  (for P13); every message, good or bad, also becomes a KafkaMessage (for P19 and P20).
CAREFUL: prove logs in as hawk_audit, which can read everything and write nothing (V7). Never
  point AUDIT_DB_DSN at an owner login.
Safe to change: the addresses (environment variables below).
"""

from __future__ import annotations  # Modern type hints.

import json  # Kafka values are JSON text.
import os  # Settings from environment variables.
import time  # A time limit on the Kafka read.
import uuid  # A throwaway consumer group name.
from datetime import datetime  # Parsing the switch's timestamps.

import httpx  # Talks to the switch.
import psycopg  # Postgres driver.
from psycopg.rows import dict_row  # Rows as dicts.

from hawk.prove import contract, lakeread  # Phase 7: the judge's poison detector and Iceberg reader.
from hawk.prove.snapshot import (Account, Adjustment, Break, Entry, FileLine, Journal, KafkaEvent, KafkaMessage,
                                 OutboxEvent, Payment, Posting, SettlementFile, Snapshot, SwitchTxn, Transition)

# CHANGE ME: where things are. Defaults match compose.yaml on this laptop.
# CAREFUL: 127.0.0.1, never "localhost". Windows tries localhost as ::1 (IPv6) first; Docker listens only on
# 127.0.0.1, and the ::1 attempt hangs until its timeout instead of failing at once (met Dec 22, 2026).
AUDIT_DSN = os.environ.get("AUDIT_DB_DSN", "postgresql://hawk_audit:audit_local_only@127.0.0.1:5442/ledger")
# Addresses, changeable with environment variables.
SWITCH_URL = os.environ.get("SWITCH_URL", "http://127.0.0.1:8090")
KAFKA = os.environ.get("KAFKA_BOOTSTRAP", "127.0.0.1:29092")
TOPICS = ["hawk.ledger.entries.v1", "hawk.ledger.payments.v1"]


# Raised when a source does not answer. Then there is no verdict at all.
class SourceUnavailable(RuntimeError):
    """A source could not be read. prove stops with exit code 2: an unread source is not a pass."""


# Database ids become text, so they can be compared everywhere.
def _s(v) -> str | None:
    """UUIDs from Postgres -> text, so they compare equal to the text ids inside JSON."""
    return None if v is None else str(v)


# Reads all tables in ONE transaction, so they fit together.
def load_postgres(snap: Snapshot, dsn: str = AUDIT_DSN) -> None:
    """Fills every Postgres part of the snapshot from one consistent, read-only transaction."""
    try:
        conn = psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5)
    except psycopg.OperationalError as ex:
        raise SourceUnavailable(f"Postgres: {ex}") from ex
    with conn:
        # CAREFUL: REPEATABLE READ = every query below sees the same instant. READ ONLY = belt and braces.
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        q = conn.execute
        # When exactly the picture was taken.
        snap.info["postgres_at"] = q("SELECT now() AS t").fetchone()["t"].isoformat()
        snap.info["postgres_snapshot"] = q("SELECT pg_current_snapshot()::text AS s").fetchone()["s"]
        # Table by table into the objects of snapshot.py.
        for r in q("SELECT id, code, kind, normal_side FROM accounts"):
            snap.accounts[_s(r["id"])] = Account(_s(r["id"]), r["code"], r["kind"], r["normal_side"])
        for r in q("SELECT account_id, balance_paise, last_seq FROM account_balances"):
            snap.balances[_s(r["account_id"])] = (r["balance_paise"], r["last_seq"])
        for r in q("SELECT id, payment_id, kind FROM journals"):
            snap.journals[_s(r["id"])] = Journal(_s(r["id"]), _s(r["payment_id"]), r["kind"])
        snap.entries = [Entry(_s(r["id"]), _s(r["journal_id"]), _s(r["account_id"]), r["side"], r["amount_paise"],
                              r["account_seq"], r["balance_after"], r["posted_at"])
                        for r in q("SELECT * FROM ledger_entries")]
        # Payments and their history.
        for r in q("SELECT id, type, state, amount_paise, from_account, to_account, rrn, original_payment_id, "
                   "version, created_at FROM payments"):
            snap.payments[_s(r["id"])] = Payment(_s(r["id"]), r["type"], r["state"], r["amount_paise"],
                                                 _s(r["from_account"]), _s(r["to_account"]), r["rrn"],
                                                 _s(r["original_payment_id"]), r["version"], r["created_at"])
        snap.transitions = [Transition(_s(r["payment_id"]), r["from_state"], r["to_state"], r["at"], _s(r["id"]))
                            for r in q("SELECT id, payment_id, from_state, to_state, at FROM payment_transitions")]
        snap.idempotency = [(r["key"], _s(r["payment_id"])) for r in q("SELECT key, payment_id FROM idempotency_keys")]
        # When was the outbox installed? Ledger history older than that never had events.
        row = q("SELECT installed_on FROM flyway_schema_history WHERE version = '5' AND success").fetchone()
        snap.outbox_since = row["installed_on"].astimezone() if row else None
        snap.outbox = [OutboxEvent(_s(r["id"]), r["aggregatetype"], r["payload"].get("entry_id"),
                                   r["payload"].get("payment_id"), r["payload"].get("account_id"),
                                   r["payload"].get("account_seq"), r["payload"].get("to_state"),
                                   r["payload"].get("version"), r["payload"].get("currency"))
                       for r in q("SELECT id, aggregatetype, payload FROM outbox")]
        # Settlement files, their lines, bookings, corrections and breaks.
        snap.files = [SettlementFile(r["sha256"], r["cycle"], r["cutoff"])
                      for r in q("SELECT sha256, cycle, cutoff FROM recon.settlement_files")]
        snap.lines = [FileLine(r["sha256"], r["cycle"], r["rrn"], r["direction"], r["amount_paise"])
                      for r in q("SELECT sha256, cycle, rrn, direction, amount_paise FROM recon.settlement_items")]
        snap.postings = [Posting(r["cycle"], r["file_sha256"], _s(r["journal_id"]), r["matched_outward"],
                                 r["matched_inward"], r["file_outward"], r["file_inward"])
                         for r in q("SELECT * FROM settlement_postings")]
        snap.adjustments = [Adjustment(r["reference"], _s(r["journal_id"]), r["debit_code"], r["credit_code"],
                                       r["amount_paise"]) for r in q("SELECT * FROM adjustments")]
        snap.breaks = {r["rrn"]: Break(r["rrn"], r["break_type"], r["state"])
                       for r in q("SELECT rrn, break_type, state FROM recon.breaks")}
    # CAREFUL: flyway's installed_on has no time zone. Flyway writes it in the ledger JVM's local
    # time zone, and astimezone() above reads it in this machine's local time zone. That matches
    # because the ledger and prove run on the same laptop. On a fresh stack it does not matter:
    # V5 is installed before the first entry exists.


# What the network knows.
def load_switch(snap: Snapshot, url: str = SWITCH_URL) -> None:
    """The network's own log. Read AFTER Postgres, so anything Hawk has, the switch had first."""
    try:
        rows = httpx.get(f"{url}/sim/admin/truth", timeout=30).raise_for_status().json()
    except httpx.HTTPError as ex:
        raise SourceUnavailable(f"switch: {ex}") from ex
    snap.switch = [SwitchTxn(t["rrn"], t["direction"], t["status"], t["amount_paise"],
                             datetime.fromisoformat(t["created_at"])) for t in rows]
    snap.info["switch_rows"] = len(rows)


# Reads every message of both topics, from the first to the newest.
def read_kafka_raw(bootstrap: str = KAFKA, timeout_s: float = 120,
                   marks: dict | None = None) -> list[tuple[str, int, int, bytes | None, bytes | None]]:
    """
    Every message on both topics, from the first offset to the end that exists right now, as
    (topic, partition, offset, key, value). Used by load_kafka and by the chaos consumer scenario.
    CAREFUL: a fresh random group and enable.auto.commit=False, so this read is invisible to
    every real consumer: no offsets are saved anywhere.
    marks: if given, filled with (topic, partition) -> (first offset Kafka still keeps, end offset) for
    EVERY partition, empty ones included. The bronze check needs both ends.
    """
    from confluent_kafka import Consumer, KafkaException, TopicPartition  # Imported here: only this source needs it.

    consumer = Consumer({"bootstrap.servers": bootstrap, "group.id": f"hawk-prove-{uuid.uuid4()}",
                         "enable.auto.commit": False, "auto.offset.reset": "earliest"})
    try:
        meta = consumer.list_topics(timeout=10)  # Fails fast if Kafka is down.
        # Note where each partition ends right now. We read exactly up to there.
        ends, parts = {}, []
        for topic in TOPICS:
            if topic not in meta.topics:
                continue  # Topic not created yet = no events published yet (P13 then reports every outbox row as lost).
            for pid in meta.topics[topic].partitions:
                low, high = consumer.get_watermark_offsets(TopicPartition(topic, pid), timeout=10)
                if marks is not None:
                    marks[(topic, pid)] = (low, high)
                if high > low:
                    ends[(topic, pid)] = high  # Read up to here: everything that existed when we started.
                    parts.append(TopicPartition(topic, pid, low))
    except KafkaException as ex:
        consumer.close()
        raise SourceUnavailable(f"Kafka: {ex}") from ex
    out = []
    if parts:
        consumer.assign(parts)  # Read exactly these partitions from their start, no group balancing.
        done: set = set()
        give_up = time.time() + timeout_s  # CAREFUL: never hang forever if Kafka stops answering mid-read.
        # Go on until every partition is done, or the time is up.
        while len(done) < len(ends):
            if time.time() > give_up:
                consumer.close()
                raise SourceUnavailable(f"Kafka: read of {len(ends)} partitions did not finish in {timeout_s} s")
            for m in consumer.consume(num_messages=1000, timeout=5):
                if m.error():
                    continue
                key = (m.topic(), m.partition())
                if m.offset() < ends[key]:
                    out.append((m.topic(), m.partition(), m.offset(), m.key(), m.value()))
                if m.offset() >= ends[key] - 1:
                    done.add(key)
    consumer.close()
    return out


# Turns raw messages into events and checks each against the contract.
def load_kafka(snap: Snapshot, dsn: str = AUDIT_DSN, bootstrap: str = KAFKA) -> None:
    """Every good event in Kafka, for P13 (compared with the outbox), and every raw message, for P19/P20."""
    events: list[KafkaEvent] = []
    messages: list[KafkaMessage] = []
    for topic, part, offset, key, value in read_kafka_raw(bootstrap, marks=snap.kafka_marks):
        reason = contract.reject_reason(topic, value)  # The judge's OWN verdict: good event or poison?
        messages.append(KafkaMessage(topic, part, offset, lakeread.fingerprint(key), lakeread.fingerprint(value), reason))
        if reason is None:  # Only a real event can be compared with the outbox. Poison is P20's job.
            ev = json.loads(value)
            events.append(KafkaEvent(ev["event_id"], topic, ev["event_type"]))
    # Kafka may already hold events NEWER than the Postgres picture. Ask the live outbox about every
    # event the picture does not know; the ones it has are simply newer, not invented.
    known = {o.id for o in snap.outbox}
    # Events that are newer than our picture of Postgres are not "invented", only new. Leave them out.
    unknown = sorted({e.event_id for e in events if e.event_id not in known and e.event_type != "test.forged"})
    newer: set[str] = set()
    if unknown:
        with psycopg.connect(dsn) as conn:
            newer = {str(r[0]) for r in conn.execute("SELECT id FROM outbox WHERE id::text = ANY(%s)", (unknown,))}
    snap.kafka = [e for e in events if e.event_id not in newer]
    snap.messages = messages
    snap.info["kafka_messages_read"] = len(messages)
    snap.info["kafka_poison_messages"] = len(messages) - len(events)
    snap.info["kafka_events_newer_than_picture"] = len(newer)


# Reads the lake.
def load_lake(snap: Snapshot) -> None:
    """Phases 7-8: every lake table, read from its files. A table that was never created reads as empty,
    so the checks then report everything as missing from it (which is the truth)."""
    try:
        lake = lakeread.read_bronze()
        sg = lakeread.read_silver_gold()
    except lakeread.LakeUnreadable as ex:
        raise SourceUnavailable(f"lake: {ex}") from ex
    snap.bronze, snap.dlq, snap.lake_problems = lake["bronze"], lake["dlq"], lake["problems"] + sg["problems"]
    for name in ("silver_entries", "silver_payment_events", "silver_payments", "gold_movement", "gold_flow",
                 "gold_payments"):
        setattr(snap, name, sg[name])
    # Every snapshot id the judge read. Iceberg keeps them, so `hawk lake timetravel <report>` can re-read
    # exactly this data later, even after many more commits (ARCHITECTURE.md 11.3).
    snap.info["bronze_snapshot_id"] = lake["bronze_snapshot"]
    snap.info["dlq_snapshot_id"] = lake["dlq_snapshot"]
    snap.info["lake_snapshot_ids"] = {"bronze.events": lake["bronze_snapshot"], "bronze.dlq": lake["dlq_snapshot"],
                                      **sg["snapshots"]}
    snap.info["silver_entries_columns"] = sg["columns"]["silver.entries"]  # Shows schema evolution over time.
    if lake["bronze_snapshot"] is None:
        snap.info["lake_note"] = "the lake has never run: uv run hawk lake run"


# Takes the whole picture. Sources in "skip" are left out.
def take(skip: set[str] = frozenset()) -> Snapshot:
    """The whole picture. skip may hold 'switch', 'kafka' and/or 'lake' ('bronze' is the Phase 7 name for
    'lake'); Postgres is never optional. Without Kafka, bronze cannot be judged (P19, P20 SKIP), but silver
    and gold still can: they are judged against Postgres (P21, P22)."""
    snap = Snapshot()
    load_postgres(snap)
    if "switch" not in skip:
        load_switch(snap)
    if "kafka" not in skip:
        load_kafka(snap)
    if not {"lake", "bronze"} & set(skip):
        load_lake(snap)  # Read LAST: the lake can only lag Kafka and Postgres, never lead them.
    return snap
