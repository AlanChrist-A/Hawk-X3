"""engine.py - imports settlement files, runs reconciliation, ages breaks, and asks for settlement.

What this file does:
  import_file()  checks a file (fileformat.py) and stores it ONCE (SHA-256 = its identity).
  run()          loads the three sources, classifies every RRN (classify.py), updates breaks
                 (OPEN -> AUTO_CLEARED when a timing item matches later), logs the run, and asks
                 the ledger to post settlement for each newly imported cycle.
  adjust()       asks the ledger for an ADJUSTMENT journal and marks the break ADJUSTED/WRITTEN_OFF.
  ageing()       open breaks grouped by how many cycles they have stayed open.
Where the data comes from (three INDEPENDENT sources):
  ledger      -> Postgres `payments`, read with the read-only login hawk_recon
  switch log  -> the switch's GET /sim/admin/truth (the network's own record)
  files       -> recon.settlement_files / recon.settlement_items (what we imported)
CAREFUL: this file never writes a ledger table. Its login cannot, and money changes go
  through the ledger's HTTP API (/internal/settlement/post and /internal/adjustments).
Safe to change: URLs and DSN (environment variables). Keep a run inside one transaction.
"""

from __future__ import annotations  # Modern type hints.

import os  # Settings from environment variables.
from collections import Counter, defaultdict  # Counting results; grouping lines by RRN.
from datetime import datetime  # Parsing the switch's timestamps.

import httpx  # Talks to the switch and the ledger.
import psycopg  # Postgres driver.
from psycopg.rows import dict_row  # Rows as dicts.
from psycopg.types.json import Jsonb  # Saves a Python dict into a JSONB column.

from hawk.recon.classify import FileRec, LedgerRec, SwitchRec, classify
from hawk.recon.fileformat import SettlementFile, parse_file

# CHANGE ME: where things are. Defaults match compose.yaml on this laptop.
DSN = os.environ.get("RECON_DB_DSN", "postgresql://hawk_recon:recon_local_only@127.0.0.1:5442/ledger")
# Where the switch and the ledger are.
SWITCH_URL = os.environ.get("SWITCH_URL", "http://127.0.0.1:8090")
LEDGER_URL = os.environ.get("LEDGER_URL", "http://127.0.0.1:8080")


# Opens a database connection as the reconciliation user.
def connect(dsn: str = DSN) -> psycopg.Connection:
    """
    A connection as hawk_recon. autocommit=True means plain reads commit on their own, and every
    `with db.transaction():` block below is a REAL transaction (all or nothing).
    CAREFUL: without autocommit, the first read would open a hidden transaction and those blocks
    would only be savepoints inside it, never committed.
    """
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


# ---------------------------------------------------------------------------
# 1. File import
# ---------------------------------------------------------------------------
def import_file(db: psycopg.Connection, name: str, raw: bytes) -> str:
    """
    Imports one file. Returns "IMPORTED" or "ALREADY_IMPORTED". Raises CorruptFile for a bad file
    and ValueError for a DIFFERENT file claiming an already imported cycle.
    """
    f: SettlementFile = parse_file(name, raw)  # Every check happens before any write.
    with db.transaction():  # All lines or none.
        # Did we import this file (same hash) or this day (same cycle) before?
        seen = db.execute("SELECT sha256, cycle FROM recon.settlement_files WHERE sha256 = %s OR cycle = %s",
                          (f.sha256, f.cycle)).fetchone()
        if seen and seen["sha256"] == f.sha256:
            return "ALREADY_IMPORTED"  # Rule 9.2.2: the same file twice changes nothing.
        if seen:  # Same cycle, different bytes: someone resent a changed file. A person must decide.
            raise ValueError(f"cycle {f.cycle} was already imported from a different file")
        # The file and its lines are saved in one transaction: all or nothing.
        db.execute("""INSERT INTO recon.settlement_files (sha256, cycle, file_name, cutoff, row_count, sum_paise)
                      VALUES (%s, %s, %s, %s, %s, %s)""",
                   (f.sha256, f.cycle, f.name, f.cutoff, len(f.lines), f.total_paise))
        with db.cursor() as cur:
            cur.executemany("""INSERT INTO recon.settlement_items (sha256, line_no, cycle, rrn, direction, amount_paise)
                               VALUES (%s, %s, %s, %s, %s, %s)""",
                            [(f.sha256, ln.line_no, f.cycle, ln.rrn, ln.direction, ln.amount_paise) for ln in f.lines])
    return "IMPORTED"


# ---------------------------------------------------------------------------
# 2. Loading the three sources
# ---------------------------------------------------------------------------
def load_ledger(db: psycopg.Connection) -> dict[str, list[LedgerRec]]:
    """Every network payment Hawk has, by RRN. (On-us payments have no RRN.)"""
    out: dict[str, list[LedgerRec]] = defaultdict(list)
    # Group our payments by RRN.
    for r in db.execute("SELECT rrn, type, state, amount_paise FROM payments WHERE rrn IS NOT NULL"):
        out[r["rrn"]].append(LedgerRec(r["type"], r["state"], r["amount_paise"]))
    return out


# The same for the network's log.
def load_switch(cutoffs: list[tuple[int, datetime]], switch_url: str = SWITCH_URL) -> dict[str, list[SwitchRec]]:
    """The network's log, by RRN. expected_cycle = first cycle whose cutoff is at or after the payment."""
    rows = httpx.get(f"{switch_url}/sim/admin/truth", timeout=30).raise_for_status().json()
    out: dict[str, list[SwitchRec]] = defaultdict(list)
    for t in rows:
        created = datetime.fromisoformat(t["created_at"])  # When the network first saw it.
        expected = next((c for c, cut in cutoffs if created <= cut), None)  # cutoffs are sorted by cycle.
        # In which cycle should this payment appear? The first one that closed after it.
        out[t["rrn"]].append(SwitchRec(t["direction"], t["status"], t["amount_paise"], expected))
    return out


# The same for the lines of all files.
def load_files(db: psycopg.Connection) -> tuple[dict[str, list[FileRec]], list[tuple[int, datetime]]]:
    """Every imported settlement line by RRN, plus (cycle, cutoff) for every imported file."""
    out: dict[str, list[FileRec]] = defaultdict(list)
    for r in db.execute("SELECT rrn, direction, amount_paise, cycle FROM recon.settlement_items ORDER BY cycle, line_no"):
        out[r["rrn"]].append(FileRec(r["direction"], r["amount_paise"], r["cycle"]))
    # When each day was closed.
    cutoffs = [(r["cycle"], r["cutoff"]) for r in db.execute("SELECT cycle, cutoff FROM recon.settlement_files ORDER BY cycle")]
    return out, cutoffs


# ---------------------------------------------------------------------------
# 3. The run
# ---------------------------------------------------------------------------
def run(db: psycopg.Connection, switch_url: str = SWITCH_URL, ledger_url: str = LEDGER_URL,
        post_settlement: bool = True) -> dict:
    """One full reconciliation. Safe to repeat: a new run recomputes everything from the sources."""
    files, cutoffs = load_files(db)
    latest = cutoffs[-1][0] if cutoffs else 0  # Newest imported cycle (0 = none yet).
    # Load all three opinions...
    ledger = load_ledger(db)
    switch = load_switch(cutoffs, switch_url)
    results: dict[str, tuple[str, str]] = {}  # RRN -> (result, detail).
    for rrn in set(ledger) | set(switch) | set(files):  # Every RRN any source mentions.
        # ...and compare them for every RRN that any of them knows.
        results[rrn] = classify(ledger.get(rrn, []), switch.get(rrn, []), files.get(rrn, []), latest)

    with db.transaction():  # CAREFUL: the run log and every break change commit together.
        # Each run gets a number, so we can see later what was found when.
        run_id = db.execute("INSERT INTO recon.runs (up_to_cycle) VALUES (%s) RETURNING id", (latest,)).fetchone()["id"]
        # The breaks we already know.
        existing = {r["rrn"]: r for r in db.execute("SELECT rrn, break_type, state FROM recon.breaks")}
        for rrn, (result, detail) in results.items():
            # New, known, or gone?
            old = existing.get(rrn)
            # It matches now: an open break clears itself, for example when a late file has arrived.
            if result == "MATCHED":
                if old and old["state"] == "OPEN":  # It was wrong before and is right now (e.g. a late line arrived).
                    db.execute("""UPDATE recon.breaks SET state = 'AUTO_CLEARED', closed_at = now(), last_seen_run = %s,
                                  detail = %s WHERE rrn = %s""", (run_id, detail, rrn))
                continue
            if old is None:  # A new break. Ageing starts now.
                # A new break.
                db.execute("""INSERT INTO recon.breaks (rrn, break_type, state, first_seen_run, last_seen_run, detail)
                              VALUES (%s, %s, 'OPEN', %s, %s, %s)""", (rrn, result, run_id, run_id, detail))
            # A known one: update it. A break that a person has closed stays closed.
            elif old["state"] in ("OPEN", "AUTO_CLEARED"):
                # Still (or again) wrong. The type may change, e.g. TIMING -> MISSING_IN_SETTLEMENT once
                # the window passes. CAREFUL: opened_at is kept, so the age keeps counting.
                db.execute("""UPDATE recon.breaks SET break_type = %s, state = 'OPEN', closed_at = NULL,
                              last_seen_run = %s, detail = %s WHERE rrn = %s""", (result, run_id, detail, rrn))
            # ADJUSTED or WRITTEN_OFF breaks stay closed: a person already decided.
        summary = dict(Counter(r for r, _ in results.values()))  # e.g. {"MATCHED": 950, "TIMING": 3}
        # Save the summary of this run.
        db.execute("UPDATE recon.runs SET finished_at = now(), summary = %s WHERE id = %s", (Jsonb(summary), run_id))

    # Last step: book the settlement money.
    postings = settle_new_cycles(db, results, ledger_url) if post_settlement else []
    return {"run_id": run_id, "up_to_cycle": latest, "summary": summary, "settlements": postings}


# Sends one settlement posting per file that has not been settled.
def settle_new_cycles(db: psycopg.Connection, results: dict[str, tuple[str, str]], ledger_url: str) -> list[dict]:
    """
    For each imported cycle the ledger has not settled yet: add up the file's lines, and the part
    of them reconciliation MATCHED, and ask the ledger to post the settlement journal.
    Unmatched file money lands in 1900 Suspense (JournalRecipe.settlementCycle).
    """
    done = {r["cycle"] for r in db.execute("SELECT cycle FROM settlement_postings")}  # Read-only view of the ledger.
    answers = []
    # Oldest day first.
    for f in db.execute("SELECT sha256, cycle FROM recon.settlement_files ORDER BY cycle").fetchall():
        if f["cycle"] in done:
            continue  # Already settled: never twice.
        totals = {"fo": 0, "fi": 0, "mo": 0, "mi": 0}  # file/matched x outward/inward.
        # Add up: everything in the file, and the part that matched.
        for it in db.execute("SELECT rrn, direction, amount_paise FROM recon.settlement_items WHERE sha256 = %s",
                             (f["sha256"],)):
            side = "o" if it["direction"] == "OUTWARD" else "i"
            totals["f" + side] += it["amount_paise"]  # Everything the network says it settled.
            if results.get(it["rrn"], ("",))[0] == "MATCHED":
                totals["m" + side] += it["amount_paise"]  # Only lines we can explain clear our accounts.
        body = {"cycle": f["cycle"], "fileSha256": f["sha256"], "matchedOutwardPaise": totals["mo"],
                "matchedInwardPaise": totals["mi"], "fileOutwardPaise": totals["fo"], "fileInwardPaise": totals["fi"]}
        # The LEDGER does the booking. Reconciliation itself can never change money.
        r = httpx.post(f"{ledger_url}/internal/settlement/post", json=body, timeout=30)
        r.raise_for_status()  # 409 = settled differently before: stop and let a person look.
        answers.append({**body, **r.json()})
    return answers


# ---------------------------------------------------------------------------
# 4. Fixing a break, and ageing
# ---------------------------------------------------------------------------
def adjust(db: psycopg.Connection, rrn: str, debit_code: str, credit_code: str, amount_paise: int, reason: str,
           written_off: bool, ledger_url: str = LEDGER_URL) -> dict:
    """Asks the ledger for an ADJUSTMENT journal for one OPEN break, then closes the break."""
    brk = db.execute("SELECT break_type, state FROM recon.breaks WHERE rrn = %s", (rrn,)).fetchone()
    # Only an open break can be adjusted.
    if brk is None or brk["state"] != "OPEN":
        raise ValueError(f"no OPEN break for RRN {rrn}")
    ref = f"BRK-{rrn}-{brk['break_type']}"  # Same break = same reference, so a retry never posts twice.
    # The reference makes a second click harmless: the ledger books it once.
    body = {"reference": ref, "rrn": rrn, "breakType": brk["break_type"], "debitCode": debit_code,
            "creditCode": credit_code, "amountPaise": amount_paise, "reason": reason}
    r = httpx.post(f"{ledger_url}/internal/adjustments", json=body, timeout=30)
    r.raise_for_status()
    # Then close the break and note which booking fixed it.
    with db.transaction():
        db.execute("""UPDATE recon.breaks SET state = %s, closed_at = now(), adjustment_ref = %s WHERE rrn = %s""",
                   ("WRITTEN_OFF" if written_off else "ADJUSTED", ref, rrn))
    return r.json()


# How long is each break open already? Old ones come first.
def ageing(db: psycopg.Connection) -> list[dict]:
    """Open breaks with their age in cycles (latest cycle minus the cycle when first seen) and in time."""
    return db.execute("""
        SELECT b.rrn, b.break_type,
               (SELECT max(up_to_cycle) FROM recon.runs) - r.up_to_cycle AS age_cycles,
               now() - b.opened_at AS age, b.detail
        FROM recon.breaks b JOIN recon.runs r ON r.id = b.first_seen_run
        WHERE b.state = 'OPEN' ORDER BY age_cycles DESC, b.opened_at""").fetchall()
