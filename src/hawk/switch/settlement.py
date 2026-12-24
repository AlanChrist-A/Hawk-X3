"""settlement.py - the switch closes a settlement cycle and writes its settlement FILE (Phase 5).

What this file does:
  close_cycle() runs in ONE database transaction:
    1. Picks the next cycle number and the cutoff time (now).
    2. Optionally injects faults (tests and chaos only) and writes each one to a hidden
       FAULT MANIFEST. Reconciliation never sees the manifest; the Phase 5 test uses it
       afterwards to measure precision and recall (ARCHITECTURE.md 9.3).
    3. Collects every SUCCESS payment before the cutoff that no earlier cycle settled.
    4. Writes the file: header, one line per payment, a TRAILER with control totals, and a
       SIGNATURE line (HMAC-SHA256) so the receiver can prove the file came from us unchanged.
Why a file and not an API: real networks (NPCI for UPI) send settlement reports as files once per
  cycle. Files can arrive late, twice, cut short or altered, and Hawk must cope with all of it.

File format (version v1):
    HAWKSETTLE,v1,cycle=3,cutoff=2026-12-04T10:00:00.123456+00:00
    rrn,direction,amount_paise
    HK0001...,OUTWARD,5000
    TRAILER,count=1,sum=5000
    SIGNATURE,hmac-sha256=<64 hex characters, computed over every byte above this line>

Fault types (each RRN gets at most one) and the break reconciliation SHOULD report:
    drop             a settled payment is left out of the file            -> MISSING_IN_SETTLEMENT
    delay            a payment is held back to the NEXT cycle's file      -> TIMING (then auto-clears)
    amount           a line's amount is changed                           -> AMOUNT_MISMATCH
    duplicate        a line appears twice                                  -> DUPLICATE
    unknown          a line nobody ever sent is added                      -> UNKNOWN_SETTLEMENT
    flip_to_failed   the switch log turns a SUCCESS outward into FAILED    -> MISSING_IN_NETWORK
    flip_to_success  the switch log turns a FAILED outward into SUCCESS    -> STATUS_MISMATCH
    phantom          the switch log gains an inward payment Hawk never got -> MISSING_IN_LEDGER
Safe to change: fault types (add the expected break to EXPECTED_BREAK). CAREFUL: the HMAC key
  must be the same on the reconciliation side (env SETTLEMENT_HMAC_KEY).
"""

from __future__ import annotations  # Modern type hints.

import hashlib  # SHA-256 fingerprint of the file.
import hmac  # Keyed signature of the file.
import os  # Reads the signing key from the environment.
import random  # Seeded choice of which payments get a fault.
import secrets  # Random RRNs for fake lines.

import psycopg  # Postgres driver.

# CAREFUL: a shared secret. Real networks use certificates or PGP; HMAC keeps the idea simple.
# CHANGE ME: set SETTLEMENT_HMAC_KEY anywhere except this laptop.
HMAC_KEY = os.environ.get("SETTLEMENT_HMAC_KEY", "settlement_local_only").encode()

# Which break each fault must produce (the "answer key" of the measurement).
EXPECTED_BREAK = {
    "drop": "MISSING_IN_SETTLEMENT",
    "delay": "TIMING",
    "amount": "AMOUNT_MISMATCH",
    "duplicate": "DUPLICATE",
    "unknown": "UNKNOWN_SETTLEMENT",
    "flip_to_failed": "MISSING_IN_NETWORK",
    "flip_to_success": "STATUS_MISMATCH",
    "phantom": "MISSING_IN_LEDGER",
}

# Extra tables. switch_txns gets a column saying which cycle settled each payment.
SCHEMA = """
ALTER TABLE switch_txns ADD COLUMN IF NOT EXISTS settlement_cycle INTEGER;   -- NULL = not settled yet.
CREATE TABLE IF NOT EXISTS settlement_cycles (
    cycle      INTEGER     PRIMARY KEY,            -- 1, 2, 3 ...
    cutoff     TIMESTAMPTZ NOT NULL,               -- Payments before this time belong to this cycle (or an earlier one).
    file_name  TEXT        NOT NULL,               -- e.g. HAWK_SETTLE_0003.csv
    file_text  TEXT        NOT NULL,               -- The exact file, so it can be downloaded again and again.
    sha256     TEXT        NOT NULL                -- Fingerprint of file_text.
);
CREATE TABLE IF NOT EXISTS fault_manifest (        -- HIDDEN answer key. Reconciliation never reads this.
    cycle          INTEGER NOT NULL,
    rrn            TEXT    NOT NULL,
    fault          TEXT    NOT NULL,               -- One of EXPECTED_BREAK's keys.
    expected_break TEXT    NOT NULL,               -- What reconciliation should report.
    detail         TEXT    NOT NULL,               -- Plain words, e.g. "amount 5000 -> 5137".
    PRIMARY KEY (cycle, rrn, fault)
);
"""


# A signature: a hash that only someone with the secret key can make. One changed letter gives another signature.
def sign(body: str) -> str:
    """HMAC-SHA256 of the file body, as hex. Same key + same bytes = same signature."""
    return hmac.new(HMAC_KEY, body.encode(), hashlib.sha256).hexdigest()


# Writes the file: header, column names, one line per payment, trailer with count and sum, signature.
def render(cycle: int, cutoff_iso: str, lines: list[tuple[str, str, int]]) -> str:
    """Builds the file text. Totals are computed from the lines actually written."""
    out = [f"HAWKSETTLE,v1,cycle={cycle},cutoff={cutoff_iso}", "rrn,direction,amount_paise"]  # Header + column names.
    out += [f"{rrn},{direction},{amount}" for rrn, direction, amount in lines]  # One line per payment.
    out.append(f"TRAILER,count={len(lines)},sum={sum(a for _, _, a in lines)}")  # Control totals.
    body = "\n".join(out) + "\n"  # Every line ends with \n, including the trailer.
    return body + f"SIGNATURE,hmac-sha256={sign(body)}\n"  # Signature covers every byte above it.


# Closes one settlement day in one database transaction: plant faults, choose payments, write the file.
def close_cycle(conn: psycopg.Connection, faults: dict[str, int], seed: int) -> dict:
    """
    Closes the next cycle. `conn` must NOT be in autocommit: everything below is one transaction,
    so a crash halfway leaves no half-written cycle. Returns the public facts (never the manifest).
    """
    rng = random.Random(seed)  # Seeded: the same seed picks the same payments again.
    used: set[str] = set()  # RRNs that already got a fault (one fault per RRN keeps the answer key clear).
    manifest: list[tuple[str, str, str]] = []  # (rrn, fault, detail) for this cycle.

    # A helper that picks random victims for a fault.
    def pick(rows: list[dict], n: int) -> list[dict]:
        """Chooses up to n rows that have no fault yet."""
        free = [r for r in rows if r["rrn"] not in used]  # Skip RRNs already faulted.
        chosen = rng.sample(free, min(n, len(free)))  # Random, without repeats.
        used.update(r["rrn"] for r in chosen)  # Mark them as taken.
        return chosen

    with conn.cursor() as cur:
        # CAREFUL: one close at a time. The advisory lock is released at COMMIT.
        cur.execute("SELECT pg_advisory_xact_lock(4242)")
        # The next cycle number and the time up to which payments belong to it.
        cur.execute("SELECT coalesce(max(cycle), 0) + 1 AS c, now() AS cutoff FROM settlement_cycles")
        head = cur.fetchone()
        cycle, cutoff = head["c"], head["cutoff"]  # now() = this transaction's start time.
        # One fault per RRN across ALL cycles: e.g. a payment delayed last cycle must not be dropped now,
        # or the answer key would hold two different "right answers" for it.
        cur.execute("SELECT rrn FROM fault_manifest")
        used.update(r["rrn"] for r in cur.fetchall())

        # ---- 1. Switch-log faults. They change what counts as SUCCESS, so they come first.
        cur.execute("""SELECT rrn FROM switch_txns WHERE direction = 'OUTWARD' AND status = 'SUCCESS'
                       AND settlement_cycle IS NULL AND created_at <= %s ORDER BY rrn""", (cutoff,))
        # Fault: the log says FAILED although the money moved.
        for r in pick(cur.fetchall(), faults.get("flip_to_failed", 0)):
            cur.execute("UPDATE switch_txns SET status = 'FAILED', reason = 'SIM_LOG_FAULT', updated_at = now() WHERE rrn = %s",
                        (r["rrn"],))
            # Every planted fault goes into the manifest, our answer key.
            manifest.append((r["rrn"], "flip_to_failed", "switch log says FAILED, money really moved"))
        cur.execute("""SELECT rrn FROM switch_txns WHERE direction = 'OUTWARD' AND status = 'FAILED'
                       AND amount_paise IS NOT NULL AND settlement_cycle IS NULL ORDER BY rrn""")
        # Fault: the log says SUCCESS although the payment was refused.
        for r in pick(cur.fetchall(), faults.get("flip_to_success", 0)):
            cur.execute("UPDATE switch_txns SET status = 'SUCCESS', reason = NULL, updated_at = now() WHERE rrn = %s",
                        (r["rrn"],))
            manifest.append((r["rrn"], "flip_to_success", "switch log says SUCCESS for a declined payment"))
        # Phantom inward payments go to accounts Hawk really has (taken from earlier inward payments).
        cur.execute("SELECT DISTINCT payee FROM switch_txns WHERE direction = 'INWARD' AND payee IS NOT NULL ORDER BY payee")
        # Real account ids, so an invented payment looks believable.
        payees = [r["payee"] for r in cur.fetchall()]
        for _ in range(faults.get("phantom", 0) if payees else 0):  # No known Hawk account = no phantom possible.
            rrn = "SW" + secrets.token_hex(7).upper()  # Looks like a real inward RRN.
            amount = rng.randint(100, 50_000)  # CHANGE ME: phantom amount range, in paise.
            # Fault: an inward payment that Hawk never received.
            cur.execute("""INSERT INTO switch_txns (rrn, direction, payer, payee, amount_paise, status, created_at)
                           VALUES (%s, 'INWARD', 'phantom@otherbank', %s, %s, 'SUCCESS', %s)""",
                        (rrn, rng.choice(payees), amount, cutoff))
            used.add(rrn)
            manifest.append((rrn, "phantom", f"inward {amount} paise that Hawk never received"))

        # ---- 2. The cycle's payments: SUCCESS, not settled yet, before the cutoff.
        cur.execute("""SELECT rrn, direction, amount_paise FROM switch_txns
                       WHERE status = 'SUCCESS' AND settlement_cycle IS NULL AND created_at <= %s
                       ORDER BY created_at, rrn""", (cutoff,))
        # All payments that belong to this day.
        rows = cur.fetchall()
        delayed = {r["rrn"] for r in pick(rows, faults.get("delay", 0))}  # Held back: left for the next cycle.
        # Fault: these come one day late.
        for rrn in delayed:
            manifest.append((rrn, "delay", "held back to the next cycle's file"))
        settled = [r for r in rows if r["rrn"] not in delayed]  # What this cycle really settles.
        # All others now belong to this cycle.
        cur.execute("UPDATE switch_txns SET settlement_cycle = %s WHERE rrn = ANY(%s)",
                    (cycle, [r["rrn"] for r in settled]))

        # ---- 3. File faults: change what the FILE says about the settled payments.
        lines = [(r["rrn"], r["direction"], r["amount_paise"]) for r in settled]
        dropped = {r["rrn"] for r in pick(settled, faults.get("drop", 0))}  # Settled, but missing from the file.
        # Fault: settled, but forgotten in the file.
        for rrn in dropped:
            manifest.append((rrn, "drop", "settled but left out of the file"))
        lines = [ln for ln in lines if ln[0] not in dropped]
        # Fault: a wrong amount.
        changed = {r["rrn"] for r in pick([r for r in settled if r["rrn"] not in dropped], faults.get("amount", 0))}
        new_lines = []
        for rrn, direction, amount in lines:
            if rrn in changed:
                bad = amount + rng.choice([-1, 1]) * rng.randint(1, min(500, amount - 1) if amount > 1 else 1)  # Never zero.
                # Never let the wrong amount become zero or negative.
                bad = bad if bad > 0 else amount + 1
                manifest.append((rrn, "amount", f"amount {amount} -> {bad}"))
                amount = bad
            new_lines.append((rrn, direction, amount))
        lines = new_lines
        # Fault: the same line twice.
        doubled = {r["rrn"] for r in pick([r for r in settled if r["rrn"] not in dropped], faults.get("duplicate", 0))}
        for rrn in doubled:
            manifest.append((rrn, "duplicate", "line written twice"))
        lines += [ln for ln in lines if ln[0] in doubled]  # Second copies go at the end.
        # Fault: a line for a payment that nobody ever sent.
        for _ in range(faults.get("unknown", 0)):
            rrn = "UNK" + secrets.token_hex(6).upper()  # An RRN that exists nowhere else.
            direction = rng.choice(["OUTWARD", "INWARD"])
            amount = rng.randint(100, 50_000)
            lines.append((rrn, direction, amount))
            manifest.append((rrn, "unknown", f"{direction} {amount} paise nobody sent"))

        # ---- 4. Write the file and the hidden manifest.
        text = render(cycle, cutoff.isoformat(), lines)
        sha = hashlib.sha256(text.encode()).hexdigest()  # Fingerprint of the exact bytes.
        # The file is stored as text, with its hash.
        name = f"HAWK_SETTLE_{cycle:04d}.csv"
        cur.execute("INSERT INTO settlement_cycles (cycle, cutoff, file_name, file_text, sha256) VALUES (%s,%s,%s,%s,%s)",
                    (cycle, cutoff, name, text, sha))
        # Write the answer key to the database.
        for rrn, fault, detail in manifest:
            cur.execute("INSERT INTO fault_manifest VALUES (%s,%s,%s,%s,%s)",
                        (cycle, rrn, fault, EXPECTED_BREAK[fault], detail))
    conn.commit()  # Everything above becomes visible at once.
    return {"cycle": cycle, "file_name": name, "sha256": sha, "lines": len(lines), "cutoff": cutoff.isoformat()}
