"""verifier.py - the verifying consumer: reads Hawk's events from Kafka and checks them.

What this file does:
    Reads hawk.ledger.entries.v1 and hawk.ledger.payments.v1 and saves every event into a
    local SQLite file. While saving it checks:
      - duplicates: the same event_id seen twice (allowed: delivery is at-least-once)
      - per-account sequence: account_seq must go 1, 2, 3 ... with no gap. On a gap the account
        is PAUSED, the gap is recorded, and later events are held (ARCHITECTURE.md 8.3). If the
        missing event arrives late (Kafka Connect replays after a crash, so this really happens),
        the account moves over the held events and un-pauses. A gap that never fills stays open.
      - payment order: a payment's version must never go backwards
      - shape: required fields from schemas/events/*.json must be present
Why it exists: Phase 4 must show that every committed event arrives and that a lost event
    would be noticed. kill_test.py reads this SQLite file to compare Kafka with Postgres.
Who uses it: kill_test.py starts it:  python -m hawk.phase4.verifier --db <file> --group <name>
What it uses: confluent-kafka and sqlite3 (built into Python).
Safe to change: the CHANGE ME values. Keep the order "save to SQLite, THEN commit the Kafka
    offset" (same as Phase 0): a crash between the two only causes a duplicate, never a loss.
"""

from __future__ import annotations

import argparse  # Reads --db and --group.
import json  # Kafka values are JSON text.
import signal  # Lets a polite stop finish the current batch.
import sqlite3  # Small local database for results.
from pathlib import Path

from confluent_kafka import Consumer  # Kafka client.

# The two topics, and the folder with the event contracts.
TOPICS = ["hawk.ledger.entries.v1", "hawk.ledger.payments.v1"]
BOOTSTRAP = "127.0.0.1:29092"  # CHANGE ME: Kafka's door for programs on the laptop (compose.yaml).
BATCH = 500  # CHANGE ME: events read per round before saving and committing.
SCHEMAS = Path(__file__).resolve().parents[3] / "schemas" / "events"
# Required fields per event type, read from the JSON Schema files (no extra library needed).
REQUIRED = {
    json.loads(p.read_text())["properties"]["event_type"]["const"]: json.loads(p.read_text())["required"]
    for p in SCHEMAS.glob("*.json")
}


# Compares the new number with the last one and says what it means.
def check_seq(last: int | None, seq: int) -> str:
    """
    Decides what one account_seq means, given the last one accepted for that account.
    Pure function, so it is easy to test (tests/phase4/test_verifier.py).
      FIRST     - first event ever seen for the account, and it is number 1
      MIDSTREAM - first event seen, but not number 1 (account existed before the outbox did)
      NEXT      - exactly the next number: accept it
      DUP       - a number we already have: a duplicate delivery, ignore it
      GAP       - jumped ahead: at least one event is missing
    """
    if last is None:
        return "FIRST" if seq == 1 else "MIDSTREAM"
    # Exactly the next one: good.
    if seq == last + 1:
        return "NEXT"
    # Seen before: a duplicate.
    if seq <= last:
        return "DUP"
    return "GAP"


# Opens the SQLite file and makes its tables.
def open_db(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")  # kill_test.py reads while we write.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS events (event_id TEXT PRIMARY KEY, topic TEXT, part INT, offs INT,
                                           key TEXT, event_type TEXT, body TEXT,
                                           acct TEXT, seq INT);  -- acct/seq only for entry events with a seq.
        CREATE INDEX IF NOT EXISTS events_acct_seq ON events (acct, seq);
        CREATE TABLE IF NOT EXISTS accounts (account_id TEXT PRIMARY KEY, last_seq INT, paused INT DEFAULT 0,
                                             started_midstream INT DEFAULT 0);
        CREATE TABLE IF NOT EXISTS gaps (account_id TEXT, expected INT, got INT, event_id TEXT);
        CREATE TABLE IF NOT EXISTS payments (payment_id TEXT PRIMARY KEY, last_version INT);
        CREATE TABLE IF NOT EXISTS problems (kind TEXT, event_id TEXT, detail TEXT);
        CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, n INT);
    """)
    return db


# Adds 1 to a counter.
def bump(db: sqlite3.Connection, name: str) -> None:
    db.execute("INSERT INTO counters VALUES (?, 1) ON CONFLICT(name) DO UPDATE SET n = n + 1", (name,))


# Handles one event.
def handle(db: sqlite3.Connection, topic: str, part: int, offs: int, key: str | None, raw: bytes | None) -> None:
    """Saves and checks one Kafka message (inside the caller's SQLite transaction)."""
    try:
        # Not even JSON? Write it down and go on.
        ev = json.loads(raw or b"")
    except ValueError:
        db.execute("INSERT INTO problems VALUES ('UNREADABLE', NULL, ?)", (f"{topic}/{part}/{offs}",))
        return
    # Does it have all fields the contract asks for?
    missing = [f for f in REQUIRED.get(ev.get("event_type"), []) if f not in ev]
    if ev.get("event_type") not in REQUIRED and ev.get("event_type") != "test.forged":
        missing = ["event_type"]
    if missing:
        db.execute("INSERT INTO problems VALUES ('BAD_SHAPE', ?, ?)", (ev.get("event_id"), ",".join(missing)))
        return
    has_seq = topic.endswith("entries.v1") and ev.get("account_seq") is not None
    # OR IGNORE: the event id is the primary key, so a second copy changes nothing.
    cur = db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?,?)",
                     (ev["event_id"], topic, part, offs, key, ev["event_type"], json.dumps(ev),
                      ev.get("account_id") if has_seq else None, int(ev["account_seq"]) if has_seq else None))
    if cur.rowcount == 0:  # Same event_id already saved: a duplicate delivery. Ignore it.
        bump(db, "duplicates")
        return

    # Check the numbering of this account.
    if has_seq:
        acct, seq = ev["account_id"], int(ev["account_seq"])
        row = db.execute("SELECT last_seq FROM accounts WHERE account_id = ?", (acct,)).fetchone()
        verdict = check_seq(row[0] if row else None, seq)
        # The first event of this account.
        if verdict in ("FIRST", "MIDSTREAM"):
            db.execute("INSERT INTO accounts (account_id, last_seq, started_midstream) VALUES (?, ?, ?)",
                       (acct, seq, 1 if verdict == "MIDSTREAM" else 0))
        # The next one. Perhaps events that waited behind a hole can follow now.
        elif verdict == "NEXT":
            # Accept it, then move over any later events we already hold (they arrived early).
            while db.execute("SELECT 1 FROM events WHERE acct = ? AND seq = ?", (acct, seq + 1)).fetchone():
                seq += 1
            db.execute("UPDATE accounts SET last_seq = ? WHERE account_id = ?", (seq, acct))
            # Still paused only if events beyond a NEW hole are held: wait for the next missing one.
            held = db.execute("SELECT 1 FROM events WHERE acct = ? AND seq > ?", (acct, seq)).fetchone()
            if not held:
                db.execute("UPDATE accounts SET paused = 0 WHERE account_id = ?", (acct,))  # Gap healed.
        # A new event with an old number: something is wrong.
        elif verdict == "DUP":
            bump(db, "seq_repeats")  # New event_id but an old seq: should never happen.
            db.execute("INSERT INTO problems VALUES ('SEQ_REPEAT', ?, ?)", (ev["event_id"], f"{acct} seq {seq}"))
        else:  # GAP: hold the event, pause the account, alert once per pause; last_seq stays before the hole.
            # A hole: something is missing before this event. Pause only THIS account, all others go on.
            bump(db, "events_held_after_gap")
            paused = db.execute("SELECT paused FROM accounts WHERE account_id = ?", (acct,)).fetchone()[0]
            if not paused:
                db.execute("INSERT INTO gaps VALUES (?, ?, ?, ?)", (acct, row[0] + 1, seq, ev["event_id"]))
                db.execute("UPDATE accounts SET paused = 1 WHERE account_id = ?", (acct,))
                print(f"GAP ALERT: account {acct} expected seq {row[0] + 1}, got {seq}", flush=True)

    # Payments have a version number instead. An old version after a new one is out of order.
    if topic.endswith("payments.v1"):
        pid, ver = ev["payment_id"], int(ev["version"])
        row = db.execute("SELECT last_version FROM payments WHERE payment_id = ?", (pid,)).fetchone()
        if row and ver < row[0]:  # An older state arrived after a newer one.
            db.execute("INSERT INTO problems VALUES ('OUT_OF_ORDER', ?, ?)", (ev["event_id"], f"{pid} v{ver} after v{row[0]}"))
        else:
            db.execute("INSERT INTO payments VALUES (?, ?) ON CONFLICT(payment_id) DO UPDATE SET last_version = ?",
                       (pid, ver, ver))


# The main loop: read, handle, save, then tell Kafka.
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)  # SQLite results file.
    ap.add_argument("--group", required=True)  # Kafka consumer group (a new one reads from the start).
    args = ap.parse_args()
    db = open_db(args.db)
    consumer = Consumer({
        "bootstrap.servers": BOOTSTRAP,
        "group.id": args.group,
        "auto.offset.reset": "earliest",  # A new group starts at the very first event.
        "enable.auto.commit": False,  # We commit ourselves, AFTER saving.
    })
    consumer.subscribe(TOPICS)
    stop = False

    # Stop politely when asked to.
    def on_stop(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)
    print("verifier running", flush=True)
    while not stop:
        # Read a handful of messages at a time.
        msgs = consumer.consume(num_messages=BATCH, timeout=1.0)
        good = [m for m in msgs if m.error() is None]
        if not good:
            continue
        with db:  # One SQLite transaction per batch: all saved, or none.
            # One transaction for the whole handful.
            for m in good:
                key = m.key().decode() if m.key() else None
                handle(db, m.topic(), m.partition(), m.offset(), key, m.value())
        consumer.commit(asynchronous=False)  # Only now tell Kafka we are done with this batch.
    consumer.close()


if __name__ == "__main__":
    main()
