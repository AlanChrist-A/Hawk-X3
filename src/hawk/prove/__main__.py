"""__main__.py - the `hawk prove` command: take the picture, run every check, exit 0 only if all pass.

Run (from the repository root, with the compose stack up):
  uv run hawk prove                     all checks, all sources
  uv run hawk prove --wait-quiet 120    first wait up to 120 s for nothing to be in flight
  uv run hawk prove --skip kafka        Kafka is not running: its checks are SKIPPED (and said so)
  uv run hawk prove --skip lake         do not read the Iceberg lake tables (P19-P22 SKIPPED)
  uv run hawk prove --catch-up-lake     run the Spark lake catch-up first (after --wait-quiet), then judge
  uv run python -m hawk.prove ...       the same, without the `hawk` launcher
Exit codes (scripts and the chaos runner rely on these):
  0  every check passed (skipped checks are listed, and only happen when you asked for them)
  1  at least one check FAILED: some paisa, event or state disagrees
  2  a source could not be read (Postgres, switch, Kafka or the lake files): NOT a pass
Output: a table on screen, and the full report in data/prove/prove-<time>.json.
Safe to change: the report folder (CHANGE ME).
"""

from __future__ import annotations  # Modern type hints.

import argparse  # Command-line parsing.
import json  # The saved report.
import sys  # Exit codes.
import time  # Waiting for quiet; timing the run.
from collections.abc import Callable  # The optional step before the picture.
from dataclasses import asdict  # Result -> dict for the JSON report.
from pathlib import Path  # Report folder.

import httpx  # Asks the switch what is still being delivered.
import psycopg  # Asks Postgres what is still PENDING.

from hawk.prove import checks, sources

OUT = Path(__file__).resolve().parents[3] / "data" / "prove"  # CHANGE ME: where reports are saved.


# Waits until no payment is on its way. A moving bank cannot be checked fairly.
def wait_quiet(seconds: float) -> bool:
    """Waits until no payment is PENDING and the switch is delivering nothing. True = quiet."""
    deadline = time.time() + seconds
    while True:
        try:
            with psycopg.connect(sources.AUDIT_DSN) as db:
                pending = db.execute("SELECT count(*) FROM payments WHERE state = 'PENDING'").fetchone()[0]
            truth = httpx.get(f"{sources.SWITCH_URL}/sim/admin/truth", timeout=30).json()
            delivering = sum(1 for t in truth if t["status"] == "DELIVERING")
        except (psycopg.OperationalError, httpx.HTTPError):
            pending = delivering = -1  # A source is down: keep waiting; take() will report it properly.
        if pending == 0 and delivering == 0:
            return True
        if time.time() > deadline:
            return False
        time.sleep(1)


# Takes the picture, runs all checks, returns (exit code, report).
def prove(skip: set[str] = frozenset(), quiet_seconds: float = 0, label: str = "",
          before_picture: Callable[[], dict] | None = None) -> tuple[int, dict]:
    """Runs everything once. Returns (exit code, report). Used by the CLI and by the chaos runner.
    before_picture: an optional step run AFTER the quiet wait and BEFORE the picture (Phase 7: the
    lake catch-up). It only moves data; the judging below never trusts what it reports."""
    started = time.time()
    if quiet_seconds:
        wait_quiet(quiet_seconds)  # If it never gets quiet, P14 will say so.
    before = None
    # Something to do first, for example bringing the lake up to date.
    if before_picture is not None:
        try:
            before = before_picture()
        except Exception as ex:  # noqa: BLE001 - a failed catch-up is reported; P19 then shows what is missing.
            before = {"error": repr(ex)}
    try:
        # The picture: all sources, read one time.
        snap = sources.take(skip)
    except sources.SourceUnavailable as ex:
        return 2, {"passed": False, "label": label, "error": str(ex)}
    # All 22 checks look at the same picture.
    results = checks.run_all(snap)
    failed = [r for r in results if r.status == "FAIL"]
    # The report. It also names what was NOT checked.
    report = {
        "passed": not failed,
        "label": label,
        "seconds": round(time.time() - started, 1),
        "skipped_on_request": sorted(skip),
        "picture": snap.info,  # When and where the picture was taken, including every lake snapshot id.
        "before_picture": before,  # e.g. the lake catch-up's own summary (information only).
        "counts": {"accounts": len(snap.accounts), "payments": len(snap.payments), "journals": len(snap.journals),
                   "entries": len(snap.entries), "outbox_events": len(snap.outbox),
                   "network_rows": len(snap.switch or []), "settled_cycles": len(snap.postings),
                   "breaks": len(snap.breaks), "kafka_messages": len(snap.messages or []),
                   "bronze_rows": len(snap.bronze or []), "dlq_rows": len(snap.dlq or []),
                   "silver_entries": len(snap.silver_entries or []), "silver_payments": len(snap.silver_payments or []),
                   "gold_rows": len(snap.gold_movement or []) + len(snap.gold_flow or []) + len(snap.gold_payments or [])},
        "checks": [asdict(r) for r in results],
        "not_built_yet": [{"invariant": i, "title": t, "why": w} for i, t, w in checks.NOT_BUILT],
    }
    return (1 if failed else 0), report


# Prints the report for people.
def print_report(report: dict) -> None:
    """The table people read. One line per check, then the first few problems of any failure."""
    if "error" in report:
        print(f"hawk prove: could not read a source: {report['error']}")
        return
    c = report["counts"]
    print(f"hawk prove  {report['picture'].get('postgres_at', '')}  "
          f"{c['payments']} payments, {c['entries']} entries, {c['outbox_events']} events, {c['settled_cycles']} settled cycles, "
          f"{c['bronze_rows']} bronze rows, {c['dlq_rows']} in the DLQ, {c.get('silver_entries', 0)} silver entries, "
          f"{c.get('gold_rows', 0)} gold rows")
    # One line for each check, with examples only if something is wrong.
    for r in report["checks"]:
        print(f"  {r['status']:4}  {r['id']}  {r['invariant']:4} {r['title']:<72} {r['bad']:>5} bad")
        if r["status"] != "PASS":
            for ex in r["examples"]:
                print(f"           - {ex}")
    for n in report["not_built_yet"]:
        print(f"  ----  {n['invariant']:<9} {n['title']} (not built yet: {n['why']})")
    print("PROVED: every check passed" if report["passed"] else "NOT PROVED: see the failures above")


# The options of the command.
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hawk prove", description="Hawk X3's final judge (Phases 6-8)")
    ap.add_argument("--skip", action="append", default=[], choices=["switch", "kafka", "lake", "bronze"],
                    help="do not read this source; its checks show SKIP (repeat for more). bronze = lake")
    ap.add_argument("--catch-up-lake", "--catch-up-bronze", dest="catch_up", action="store_true",
                    help="first run the Spark lake catch-up (uv run hawk lake run), then judge")
    ap.add_argument("--wait-quiet", type=float, default=0, metavar="SECONDS",
                    help="first wait up to this long for nothing to be in flight")
    ap.add_argument("--label", default="", help="a name saved in the report, e.g. the chaos scenario")
    args = ap.parse_args(argv)
    catch_up = None
    if args.catch_up:
        from hawk.lake import runner  # Only needed for this option (it starts a Spark container).
        catch_up = runner.run_lake
    # Run, print, save.
    code, report = prove(set(args.skip), args.wait_quiet, args.label, catch_up)
    print_report(report)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"prove-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2, default=str))
    print(f"report: {path}")
    return code


if __name__ == "__main__":
    sys.exit(main())
