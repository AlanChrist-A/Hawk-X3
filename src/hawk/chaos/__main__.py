"""__main__.py - `hawk chaos`, Break the Bank: ONE command runs every chaos scenario and fails if any paisa disagrees.

What it does, in order:
  1. CAREFUL: wipes the local Docker stack (stops it, deletes the pgdata and kafkadata volumes)
     and brings it back empty,
     unless --keep-data. Also empties .local/settlement (it belongs to the wiped switch).
  2. Builds the ledger jar if the Java code changed, starts the ledger (Flyway V1..V7 only, on purpose:
     the add_schema_field scenario rolls V8 out mid-run), registers the Debezium connector.
  3. Runs `hawk prove` on the empty bank (a baseline: the judge passes a correct, empty bank).
  4. Runs each scenario (scenarios.py). After EACH one, runs `hawk prove` on the whole bank.
     Phase 7-8: every prove first runs a Spark lake catch-up (after the quiet wait): Kafka -> bronze ->
     silver -> gold, so the whole lake is judged after every attack too (P19-P22). 1-2 minutes each.
  5. Prints a table and saves data/chaos/break-the-bank-<time>.json.
Exit code: 0 = every scenario's own checks AND every prove passed. 1 = something failed.
  2 = the run could not even start (Docker down, a ledger already running, build failed).
Run (from the repository root, Docker Desktop running; about 40-50 minutes since Phase 8. CAREFUL: keep
the laptop awake; a sleep breaks the scenarios' wall-clock time limits):
  uv run hawk chaos                    the full run (wipes local data first)
  uv run hawk chaos --list             names of the scenarios
  uv run hawk chaos --only same_payment_100_times opposite_transfers   just these (still wipes first)
  uv run hawk chaos --keep-data        no wipe (results then depend on what was already there)
"""

from __future__ import annotations  # Modern type hints.

import argparse  # Command-line parsing.
import atexit  # Stops the ledger even if the run crashes.
import json  # The saved report.
import os  # chdir to the repository root.
import shutil  # Empties the local settlement folders.
import sys  # Exit codes.
import time  # Timing each scenario.
import traceback  # A crashed scenario's reason goes into the report.
from pathlib import Path

from hawk.chaos import scenarios, stack
from hawk.lake import runner as lake_runner  # Phases 7-8: the lake catch-up before each prove.
from hawk.prove.__main__ import prove

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "data" / "chaos"  # CHANGE ME: where run folders and reports go.


def main(argv: list[str] | None = None) -> int:
    # The options of the command.
    ap = argparse.ArgumentParser(prog="hawk chaos", description="Break the Bank (Phases 6-8)")
    ap.add_argument("--only", nargs="+", metavar="NAME", help="run only these scenarios (see --list)")
    ap.add_argument("--keep-data", action="store_true", help="CAREFUL: skip the wipe; results are not comparable")
    ap.add_argument("--list", action="store_true", help="print the scenario names and stop")
    args = ap.parse_args(argv)
    # The name of a scenario is the name of its function.
    names = [s.__name__ for s in scenarios.SCENARIOS]
    if args.list:
        print("\n".join(names))
        return 0
    if args.only and set(args.only) - set(names):
        print(f"unknown scenario(s): {sorted(set(args.only) - set(names))}. Known: {names}")
        return 2
    os.chdir(ROOT)  # The recon CLI keeps its files under ./.local/settlement.
    # Each run gets its own folder.
    run_dir = OUT / time.strftime("run-%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)

    # ---- 1-2. A clean stage.
    started = time.time()
    # Prepare everything. If this fails, nothing was tested, and we say so.
    try:
        if stack.ledger_already_running():
            print("something already answers on http://127.0.0.1:8080; stop that ledger first")
            return 2
        if not args.keep_data:
            stack.reset()
            shutil.rmtree(ROOT / ".local" / "settlement", ignore_errors=True)  # Files of the wiped switch.
        stack.build_jar()
        ledger = stack.start_ledger(run_dir, fresh=not args.keep_data)
        atexit.register(ledger.stop)
    except Exception as ex:  # noqa: BLE001 - any setup failure stops the run with its reason.
        print(f"could not set up the stack: {ex}")
        return 2
    ctx = scenarios.Ctx(ledger=ledger, out=run_dir)

    # ---- 3-4. Baseline, then every scenario, each followed by prove.
    rows = []
    # First judge the empty bank. If that fails already, the test environment is broken.
    code, report = prove(quiet_seconds=60, label="baseline (empty bank)", before_picture=lake_runner.run_lake)
    rows.append({"scenario": "baseline", "passed": True, "facts": {}, "problems": [], "seconds": 0,
                 "prove": summarize(code, report)})
    # Run one scenario after the other.
    for scenario in scenarios.SCENARIOS:
        name = scenario.__name__
        if args.only and name not in args.only:
            continue
        print(f"\n=== {name}: {(scenario.__doc__ or '').strip().splitlines()[0]}")
        t0 = time.time()
        # A crash in one scenario counts as a failure, but the others still run.
        try:
            result = scenario(ctx)
        except Exception:  # noqa: BLE001 - a crashed scenario is a FAILED scenario, never a skipped one.
            result = {"passed": False, "facts": {}, "problems": ["the scenario crashed:\n" + traceback.format_exc()[-3000:]]}
        result["seconds"] = round(time.time() - t0, 1)
        # After EVERY scenario the independent judge looks at the whole bank.
        code, report = prove(quiet_seconds=scenarios.QUIET_TIMEOUT, label=f"after {name}",
                             before_picture=lake_runner.run_lake)
        (run_dir / f"prove-after-{name}.json").write_text(json.dumps(report, indent=2, default=str))
        result.update(scenario=name, prove=summarize(code, report))
        rows.append(result)
        print(f"    own checks: {'PASS' if result['passed'] else 'FAIL'}   prove: {result['prove']['verdict']}"
              f"   ({result['seconds']} s)")
        for p in result["problems"][:5]:
            print(f"      - {p}")
        for p in result["prove"]["failures"][:5]:
            print(f"      - prove: {p}")

    # ---- 5. The verdict.
    passed = all(r["passed"] and r["prove"]["verdict"] == "PROVED" for r in rows)
    # The final report. "passed" is true only when everything passed.
    final = {
        "passed": passed,
        "wiped_first": not args.keep_data,
        "minutes": round((time.time() - started) / 60, 1),
        "scenarios": rows,
        "not_built_yet": [{"scenario": s, "comes_in": w} for s, w in scenarios.NOT_BUILT],
        "final_prove": report,  # The last prove: the whole bank after every attack.
    }
    path = OUT / f"break-the-bank-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(final, indent=2, default=str))
    print_table(final)
    print(f"report: {path}")
    return 0 if passed else 1


# Makes the judge's long report short.
def summarize(code: int, report: dict) -> dict:
    """The few things the table needs from one prove report."""
    if "error" in report:
        return {"verdict": "NO PICTURE", "failures": [report["error"]], "checks_passed": 0}
    failures = [f"{c['id']} {c['title']}: {c['examples'][:2]}" for c in report["checks"] if c["status"] == "FAIL"]
    skipped = [c["id"] for c in report["checks"] if c["status"] == "SKIP"]
    verdict = "PROVED" if code == 0 and not skipped else ("NOT PROVED" if failures else "SKIPPED CHECKS")
    return {"verdict": verdict, "failures": failures, "skipped": skipped,
            "checks_passed": sum(1 for c in report["checks"] if c["status"] == "PASS"),
            "checks_total": len(report["checks"]), "counts": report["counts"],
            "lake_catch_up": report.get("before_picture")}


# The table at the end.
def print_table(final: dict) -> None:
    print("\nBREAK THE BANK" + ("" if final["wiped_first"] else "   (CAREFUL: --keep-data, not wiped first)"))
    print(f"  {'scenario':<30} {'own checks':<11} {'hawk prove':<16} {'seconds':>8}")
    for r in final["scenarios"]:
        print(f"  {r['scenario']:<30} {'PASS' if r['passed'] else 'FAIL':<11} "
              f"{r['prove']['verdict'] + ' ' + str(r['prove']['checks_passed']) + '/' + str(r['prove'].get('checks_total', '?')):<16} "
              f"{r['seconds']:>8}")
    for n in final["not_built_yet"]:
        print(f"  {n['scenario']:<30} {'NOT BUILT':<11} comes in {n['comes_in']}")
    print(f"RESULT: {'PASSED' if final['passed'] else 'FAILED'} in {final['minutes']} minutes")


if __name__ == "__main__":
    sys.exit(main())
