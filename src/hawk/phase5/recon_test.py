"""recon_test.py - Phase 5 on the real stack: inject settlement faults, reconcile, measure.

What this script does:
  1. Starts the real ledger (Flyway adds V6 on first start) against the compose Postgres and switch.
  2. Three rounds of real traffic (outward, some declined, and inward through the switch). After
     each round it waits until nothing is PENDING or DELIVERING, then closes a settlement cycle:
       cycle 1 and 2: with every fault type injected (2 of each), recorded in the hidden manifest
       cycle 3:       clean, so cycle 2's dropped lines run out of window and become MISSING
     After each close: fetch -> import -> run (which also posts the settlement journal).
  3. File-safety checks: the same file imported twice, a changed byte, a cut-short file, and a
     correctly signed DIFFERENT file for a cycle that is already imported.
  4. One adjustment: writes off an unknown outward settlement line (DR 5100 / CR 1900), twice.
  5. Measures precision and recall per break type against the fault manifest (ARCHITECTURE.md 9.3).
  6. Checks H11 for the three clearing accounts: each balance must be fully explained by
     unsettled payments and open breaks, to the paisa.
Before running (once):
  docker compose --env-file versions.env --profile core up -d --build postgres switch
  cd ledger; .\\mvnw.cmd -q -DskipTests package; cd ..
Run:    uv run python -m hawk.phase5.recon_test
Result: printed, and saved to data/phase5/recon_report.json. Exit code 0 = passed.
Note: the compose database keeps earlier phases' payments. Cycle 1 settles those too, so they are
  reconciled as well (any break among them would honestly show up as a false positive).
"""

from __future__ import annotations

import atexit  # Stops the ledger even if this script crashes.
import json
import random
import shutil
import time
import uuid
from collections import Counter
from pathlib import Path

import httpx

import hawk.phase3.kill_test as phase3  # Reuse the ledger runner.
from hawk.phase3.kill_test import JAR, LEDGER, Ledger
from hawk.recon import engine
from hawk.recon import __main__ as cli
from hawk.switch.settlement import render  # Only to forge a correctly signed "different file" (step 3).

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "data" / "phase5"
SWITCH = "http://127.0.0.1:8090"
ACCOUNTS = 12  # CHANGE ME: test accounts.
OPENING_PAISE = 2_000_000  # CHANGE ME: Rs 20,000 each.
OUTWARD_PER_ROUND = 60  # CHANGE ME: outward payments per round...
DECLINED_PER_ROUND = 8  # ...of which this many are declined by the other bank.
INWARD_PER_ROUND = 15  # CHANGE ME: inward payments per round.
# How many of each mistake we plant.
FAULTS = {"drop": 2, "delay": 2, "amount": 2, "duplicate": 2, "unknown": 2,
          "flip_to_failed": 2, "flip_to_success": 2, "phantom": 2}  # CHANGE ME: faults per faulty cycle.
# The fixed ids of the bank's own accounts.
SUSPENSE, CLEARING, RECEIVABLE = (f"00000000-0000-0000-0000-00000000{c}" for c in (1900, 2200, 1200))


# Makes payments in both directions and waits until all are finished.
def traffic(accounts: list[str], rng: random.Random) -> None:
    """One round of real payments, then wait until everything is final."""
    httpx.post(f"{SWITCH}/sim/admin/faults", json={"mode": "DECLINE", "count": DECLINED_PER_ROUND}).raise_for_status()
    with httpx.Client(timeout=30) as c:
        for i in range(OUTWARD_PER_ROUND):  # The first DECLINED_PER_ROUND get declined.
            body = {"type": "OUTWARD", "fromAccount": rng.choice(accounts), "amountPaise": rng.randint(100, 20_000),
                    "payeeVpa": f"shop{i % 5}@otherbank"}
            c.post(f"{LEDGER}/v1/payments", json=body, headers={"Idempotency-Key": f"p5-{uuid.uuid4()}"}).raise_for_status()
        for _ in range(INWARD_PER_ROUND):  # Someone at another bank pays our customers.
            c.post(f"{SWITCH}/sim/admin/inward", json={"to_account": rng.choice(accounts),
                                                       "amount_paise": rng.randint(100, 20_000)}).raise_for_status()
    deadline = time.time() + 120
    with engine.connect() as db:
        while time.time() < deadline:  # Quiet = nothing PENDING in the ledger, nothing DELIVERING on the switch.
            pending = db.execute("SELECT count(*) AS n FROM payments WHERE state = 'PENDING'").fetchone()["n"]
            delivering = sum(1 for t in httpx.get(f"{SWITCH}/sim/admin/truth").json() if t["status"] == "DELIVERING")
            if pending == 0 and delivering == 0:
                return
            time.sleep(0.5)
    raise RuntimeError("traffic did not settle down")


# Close the day, fetch the file, import it, compare.
def close_and_reconcile(faults: dict, seed: int) -> dict:
    """Close a cycle on the switch, then fetch -> import -> run, like an operator would."""
    closed = httpx.post(f"{SWITCH}/sim/settlement/close", json={**faults, "seed": seed}, timeout=60).raise_for_status().json()
    fetched = cli.fetch()
    imported = cli.import_inbox()
    with engine.connect() as db:
        result = engine.run(db)
    print(f"cycle {closed['cycle']}: {closed['lines']} lines, imported {imported}, summary {result['summary']}")
    return {"closed": closed, "fetched": fetched, "imported": imported, "run": result}


# Attacks with bad files: twice, changed, renamed.
def file_safety() -> dict:
    """Step 3: the import must refuse every bad file and ignore a repeated one."""
    first = sorted(cli.ARCHIVE.glob("HAWK_SETTLE_*.csv"))[0]  # Cycle 1's accepted file.
    raw = first.read_bytes()
    checks = {}
    # a) The same file again.
    (cli.INBOX / first.name).write_bytes(raw)
    checks["same_file_twice"] = cli.import_inbox()[0]["result"]
    # b) One changed byte (in an amount), under a new cycle's name.
    bad = bytearray(raw)
    i = raw.index(b",OUTWARD,") + 9  # First digit of the first outward amount.
    # Change one single digit.
    bad[i] = ord("9") if bad[i] != ord("9") else ord("8")
    (cli.INBOX / "HAWK_SETTLE_9001.csv").write_bytes(bytes(bad))
    # c) Cut short: the last 100 bytes are missing.
    (cli.INBOX / "HAWK_SETTLE_9002.csv").write_bytes(raw[:-100])
    # d) Correctly signed, but a DIFFERENT file for cycle 1 (a resent, altered file).
    other = render(1, "2026-12-04T00:00:00+00:00", [("HKFAKE0001", "OUTWARD", 100)]).encode()
    (cli.INBOX / "HAWK_SETTLE_9003.csv").write_bytes(other)
    for r in cli.import_inbox():
        checks[r["file"]] = r["result"]
    return checks


# A person writes off one break. Doing it twice must not book it twice.
def adjustment_demo() -> dict:
    """Step 4: write off one unknown OUTWARD line, then show a retry posts nothing new."""
    with engine.connect() as db:
        brk = db.execute("""SELECT b.rrn, i.amount_paise FROM recon.breaks b JOIN recon.settlement_items i ON i.rrn = b.rrn
                            WHERE b.break_type = 'UNKNOWN_SETTLEMENT' AND b.state = 'OPEN' AND i.direction = 'OUTWARD'
                            ORDER BY b.rrn LIMIT 1""").fetchone()
        if brk is None:
            return {"skipped": "no unknown OUTWARD line in this run"}
        reason = "Network confirmed this line was its own error and will not return it; written off."
        first = engine.adjust(db, brk["rrn"], "5100", "1900", brk["amount_paise"], reason, written_off=True)
        retry = httpx.post(f"{LEDGER}/internal/adjustments", json={
            "reference": first["reference"], "rrn": brk["rrn"], "breakType": "UNKNOWN_SETTLEMENT", "debitCode": "5100",
            "creditCode": "1900", "amountPaise": brk["amount_paise"], "reason": reason}).raise_for_status().json()
        state = db.execute("SELECT state FROM recon.breaks WHERE rrn = %s", (brk["rrn"],)).fetchone()["state"]
    return {"rrn": brk["rrn"], "amount_paise": brk["amount_paise"], "first": first, "retry_already_posted": retry["alreadyPosted"],
            "break_state": state}


# Compares what we FOUND with what was PLANTED.
def measure(manifest: list[dict]) -> dict:
    """Step 5: precision and recall per break type. truth = manifest, predicted = recon.breaks."""
    truth = {m["rrn"]: m["expected_break"] for m in manifest}
    with engine.connect() as db:
        rows = db.execute("SELECT rrn, break_type, state FROM recon.breaks").fetchall()
    predicted = {r["rrn"]: r["break_type"] for r in rows}  # Any state: a delayed line ends as TIMING + AUTO_CLEARED.
    per_type = {}
    # For each type: tp = found correctly, fp = false alarm, fn = missed.
    for t in sorted(set(truth.values()) | set(predicted.values())):
        tp = sum(1 for rrn, p in predicted.items() if p == t and truth.get(rrn) == t)  # Found, right type.
        fp = sum(1 for rrn, p in predicted.items() if p == t and truth.get(rrn) != t)  # Reported, but not injected as this type.
        fn = sum(1 for rrn, want in truth.items() if want == t and predicted.get(rrn) != t)  # Injected, missed or mislabelled.
        per_type[t] = {"injected": tp + fn, "reported": tp + fp, "true_pos": tp, "false_pos": fp, "false_neg": fn,
                       "precision": round(tp / (tp + fp), 3) if tp + fp else None,
                       "recall": round(tp / (tp + fn), 3) if tp + fn else None}
    delayed_cleared = sum(1 for r in rows if truth.get(r["rrn"]) == "TIMING" and r["state"] == "AUTO_CLEARED")
    # Breaks that nobody planted. There must be none.
    false_positives = [{"rrn": r["rrn"], "type": r["break_type"]} for r in rows if r["rrn"] not in truth]
    return {"per_type": per_type, "delayed_lines_auto_cleared": delayed_cleared,
            "delayed_lines_injected": sum(1 for v in truth.values() if v == "TIMING"),
            "breaks_not_in_manifest": false_positives}


# Can we explain the balances of the bank's own accounts, to the paisa?
def h11() -> dict:
    """
    Step 6: every paisa in the clearing accounts must be explained.
      2200 Outward Clearing  = outward payments where money moved, not yet matched in a settled file
      1200 Inward Receivable = inward payments credited, not yet matched in a settled file
      1900 Suspense          = settled file money we could not match, minus what was adjusted away
    """
    with engine.connect() as db:
        def balance(acct: str, normal: str) -> int:  # Signed by the account's normal side.
            r = db.execute("""SELECT coalesce(sum(CASE WHEN side = %s THEN amount_paise ELSE -amount_paise END), 0) AS b
                              FROM ledger_entries WHERE account_id = %s""", (normal, acct)).fetchone()
            return r["b"]
        # Items settled by a posted cycle and matched = cleared. Matched means: an RRN with no open break...
        # ...is not enough (TIMING lines are open too), so recompute from the classification of the last run.
        files, cutoffs = engine.load_files(db)
        # Compare everything once more, without using the stored results.
        latest = cutoffs[-1][0]
        ledger = engine.load_ledger(db)
        switch = engine.load_switch(cutoffs)
        result = {rrn: engine.classify(ledger.get(rrn, []), switch.get(rrn, []), files.get(rrn, []), latest)[0]
                  for rrn in set(ledger) | set(switch) | set(files)}
        posted_cycles = {r["cycle"] for r in db.execute("SELECT cycle FROM settlement_postings")}
        cleared = set()  # RRNs whose ledger money was cleared by a settlement journal.
        # Lines that matched and were settled are finished.
        for r in db.execute("SELECT rrn, cycle FROM recon.settlement_items"):
            if r["cycle"] in posted_cycles and result.get(r["rrn"]) == "MATCHED":
                cleared.add(r["rrn"])
        moved = {"POSTED", "REFUNDED"}
        # What should still be on the holding account: money that moved but is not settled.
        want_clearing = sum(recs[0].amount_paise for rrn, recs in ledger.items()
                            if recs[0].type == "OUTWARD" and recs[0].state in moved and rrn not in cleared)
        want_receivable = sum(recs[0].amount_paise for rrn, recs in ledger.items()
                              if recs[0].type == "INWARD" and recs[0].state in moved and rrn not in cleared)
        unmatched_file = 0  # Signed: outward +, inward -.
        # Lines in a file that do not match go to the suspense account 1900.
        for r in db.execute("SELECT rrn, direction, amount_paise, cycle FROM recon.settlement_items"):
            if r["cycle"] in posted_cycles and result.get(r["rrn"]) != "MATCHED":
                unmatched_file += r["amount_paise"] if r["direction"] == "OUTWARD" else -r["amount_paise"]
        adjusted = 0  # Signed effect of adjustments on suspense (debit +, credit -).
        # Corrections by a person move money out of it again.
        for a in db.execute("SELECT debit_code, credit_code, amount_paise FROM adjustments"):
            adjusted += a["amount_paise"] if a["debit_code"] == "1900" else -a["amount_paise"]
        # got = what the ledger says, want = what we can explain.
        got = {"clearing_2200": balance(CLEARING, "C"), "receivable_1200": balance(RECEIVABLE, "D"),
               "suspense_1900": balance(SUSPENSE, "D")}
        want = {"clearing_2200": want_clearing, "receivable_1200": want_receivable,
                "suspense_1900": unmatched_file + adjusted}
    return {"balance": got, "explained_by_unsettled_and_breaks": want,
            "difference": {k: got[k] - want[k] for k in got}}


# The whole test.
def main() -> int:
    if not JAR.exists():
        print(f"missing {JAR}; build it first (see this file's header)")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    phase3.OUT = OUT  # Ledger logs go to data/phase5.
    shutil.rmtree(cli.ROOT, ignore_errors=True)  # Fresh inbox/archive/rejected folders for this run.
    httpx.get(f"{SWITCH}/healthz", timeout=3).raise_for_status()
    # The test needs an empty switch, otherwise the numbers would mix.
    already = httpx.get(f"{SWITCH}/sim/settlement/files").json()
    if already:  # Re-running needs a fresh switch database (cycles and the manifest keep counting).
        print("the switch already has settlement cycles; reset the stack first (see docs/PHASE5_RESULTS.md)")
        return 2
    ledger = Ledger()
    atexit.register(ledger.stop)
    ledger.start()
    rng = random.Random(5)
    accounts = []
    for i in range(ACCOUNTS):
        r = httpx.post(f"{LEDGER}/v1/accounts", json={"name": f"recon test {i}", "kind": "CUSTOMER",
                                                      "openingDepositPaise": OPENING_PAISE})
        accounts.append(r.raise_for_status().json()["id"])

    # Three days: two with mistakes, one clean. The clean day brings the late lines.
    cycles = []
    for seed, faults in ((11, FAULTS), (12, FAULTS), (13, {})):  # Cycle 3 is clean.
        traffic(accounts, rng)
        cycles.append(close_and_reconcile(faults, seed))
    safety = file_safety()
    adjustment = adjustment_demo()
    manifest = httpx.get(f"{SWITCH}/sim/admin/fault-manifest").json()  # Read ONLY now, after reconciliation.
    # Score it.
    scores = measure(manifest)
    balances = h11()
    with engine.connect() as db:
        open_by_type = dict(Counter(r["break_type"] for r in engine.ageing(db)))
        ageing = dict(Counter(f"{r['age_cycles']} cycles" for r in engine.ageing(db)))

    # Everything found, bad files refused, balances explained, correction booked once.
    all_found = all(s["recall"] == 1.0 for s in scores["per_type"].values() if s["recall"] is not None)
    safety_ok = (safety["same_file_twice"] == "ALREADY_IMPORTED"
                 and "signature" in safety["HAWK_SETTLE_9001.csv"]
                 and safety["HAWK_SETTLE_9002.csv"].startswith("REJECTED")
                 and "different file" in safety["HAWK_SETTLE_9003.csv"])
    h11_ok = all(v == 0 for v in balances["difference"].values())
    adjust_ok = adjustment.get("break_state") == "WRITTEN_OFF" and adjustment.get("retry_already_posted") is True
    # The report.
    report = {
        "passed": all_found and safety_ok and h11_ok and adjust_ok and scores["delayed_lines_auto_cleared"] == scores["delayed_lines_injected"],
        "cycles": [{"cycle": c["closed"]["cycle"], "file_lines": c["closed"]["lines"], "summary": c["run"]["summary"],
                    "settlement": c["run"]["settlements"]} for c in cycles],
        "precision_recall": scores,
        "open_breaks_by_type": open_by_type,
        "open_breaks_by_age": ageing,
        "file_safety": safety,
        "adjustment": adjustment,
        "h11": balances,
    }
    (OUT / "recon_report.json").write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(report, indent=2, default=str))
    print("PASSED" if report["passed"] else "FAILED")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
