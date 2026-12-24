"""test_verifier.py - checks the verifier's sequence and duplicate logic without Kafka.

What it proves: a deliberately created gap is detected and pauses the account, duplicates are
ignored, an account first seen mid-stream is marked (not flagged as a gap), and the gap heals
if the missing event arrives later. Run: uv run pytest tests/phase4 -q
"""

import json
import uuid

from hawk.phase4.verifier import check_seq, handle, open_db

# The Kafka topic with the ledger lines.
TOPIC = "hawk.ledger.entries.v1"


# Builds one made-up ledger event.
def entry(acct: str, seq: int, event_id: str | None = None) -> bytes:
    """A minimal valid ledger.entry.posted event."""
    return json.dumps({
        "event_id": event_id or str(uuid.uuid4()), "event_type": "ledger.entry.posted", "schema_version": 1,
        "occurred_at": "2026-12-04T00:00:00Z", "journal_id": "j", "entry_id": str(uuid.uuid4()),
        "account_id": acct, "account_seq": seq, "side": "C", "amount_paise": 100, "balance_after": 100,
    }).encode()


# The small rule table for sequence numbers, case by case.
def test_check_seq_table():
    assert check_seq(None, 1) == "FIRST"
    assert check_seq(None, 7) == "MIDSTREAM"
    assert check_seq(3, 4) == "NEXT"
    assert check_seq(3, 3) == "DUP"
    assert check_seq(3, 5) == "GAP"


# Send 1, 2, then 4. Number 3 is missing, and the program must notice.
def test_deliberate_gap_is_detected_and_pauses_the_account(tmp_path):
    db = open_db(str(tmp_path / "v.sqlite"))
    acct = "acct-1"
    dup_id = str(uuid.uuid4())
    with db:
        handle(db, TOPIC, 0, 0, acct, entry(acct, 1))
        handle(db, TOPIC, 0, 1, acct, entry(acct, 2, dup_id))
        handle(db, TOPIC, 0, 2, acct, entry(acct, 2, dup_id))  # Same event delivered twice.
        handle(db, TOPIC, 0, 3, acct, entry(acct, 4))  # Seq 3 never arrives: a gap.
    # It wrote down the hole: expected 3, got 4.
    assert db.execute("SELECT expected, got FROM gaps").fetchall() == [(3, 4)]
    # And it stopped trusting this account (paused = 1).
    assert db.execute("SELECT last_seq, paused FROM accounts").fetchone() == (2, 1)
    # The repeated event was counted and ignored.
    assert db.execute("SELECT n FROM counters WHERE name = 'duplicates'").fetchone() == (1,)
    with db:
        handle(db, TOPIC, 0, 4, acct, entry(acct, 5))  # Arrives while paused: held, no second alert.
        handle(db, TOPIC, 0, 5, acct, entry(acct, 3))  # The missing event turns up late (a replay).
    # The account moves over the held 4 and 5 and un-pauses; still only ONE gap alert.
    assert db.execute("SELECT last_seq, paused FROM accounts").fetchone() == (5, 0)
    assert db.execute("SELECT count(*) FROM gaps").fetchone() == (1,)


# Broken events go to the problem list, never into the good data.
def test_bad_shape_is_recorded_not_saved(tmp_path):
    db = open_db(str(tmp_path / "v.sqlite"))
    with db:
        handle(db, TOPIC, 0, 0, "k", json.dumps({"event_id": "x", "event_type": "ledger.entry.posted"}).encode())
        handle(db, TOPIC, 0, 1, "k", b"not json")
    kinds = sorted(r[0] for r in db.execute("SELECT kind FROM problems"))
    assert kinds == ["BAD_SHAPE", "UNREADABLE"]
    assert db.execute("SELECT count(*) FROM events").fetchone() == (0,)
