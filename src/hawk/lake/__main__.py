"""__main__.py - the `hawk lake` command (Phases 7-8).

Run (from the repository root, with the core stack up: postgres, kafka, connect):
  uv run hawk lake run                   one catch-up run: Kafka -> bronze -> silver -> gold, then the data
                                         quality checks. Exit 1 if Spark failed OR a quality check failed.
  uv run hawk lake bronze                the same, but stop after bronze (Phase 7 behaviour)
  uv run hawk lake selftest              the Spark validator (agreed cases) + the silver/gold self-test
  uv run hawk lake show                  what every lake table holds now, read the way the judge reads them
  uv run hawk lake timetravel REPORT     re-read silver and gold AT the snapshot ids saved in an old prove
                                         report (data/prove/*.json or a chaos run's prove-after-*.json) and
                                         check they still give exactly the gold totals that report measured
Exit codes: 0 = done, 1 = the Spark job, a self-test, a quality check or a time-travel comparison failed.
The first run downloads Spark's Kafka and Iceberg jars into the ivycache volume (a minute or two).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from hawk.lake import runner


# Prints the lake's own checks and says if all passed.
def print_quality(summary: dict) -> bool:
    """Prints the pipeline's own quality checks. True = all passed."""
    silver = summary.get("silver") or {}
    for c in silver.get("quality", []):
        print(f"  {'PASS' if c['bad'] == 0 else 'FAIL'}  {c['id']}  {c['title']:<75} {c['bad']:>5} bad")
        for ex in c["examples"]:
            print(f"           - {ex}")
    return bool(silver.get("quality_passed", True))


# Reads the lake as it was when an old report was made.
def timetravel(report_path: Path) -> int:
    """Re-reads silver and gold exactly as an old prove report saw them, and compares the gold totals."""
    from hawk.prove import checks, lakeread  # The judge's own reader and totals.

    report = json.loads(report_path.read_text(encoding="utf-8"))
    report = report.get("final_prove", report)  # A Break the Bank report holds its last prove inside.
    # The report names the exact snapshots of that moment.
    ids = report.get("picture", {}).get("lake_snapshot_ids")
    p22 = next((c for c in report.get("checks", []) if c["id"] == "P22"), None)
    if not ids or p22 is None or p22["status"] == "SKIP":
        print("this report has no Phase 8 lake snapshot ids (made before Phase 8, or with --skip lake)")
        return 1
    # Read twice: the old snapshots and the current ones.
    then = lakeread.read_silver_gold(ids)
    now = lakeread.read_silver_gold()
    # The same sums, calculated again.
    measured_then = {k: v for k, v in p22["measured"].items() if k in checks.gold_totals([], [], [])}
    again = checks.gold_totals(then["gold_movement"], then["gold_flow"], then["gold_payments"])
    current = checks.gold_totals(now["gold_movement"], now["gold_flow"], now["gold_payments"])
    print(f"report {report_path.name}  (picture taken {report['picture'].get('postgres_at', '?')})")
    print(f"  {'gold total':<16} {'report said':>14} {'re-read now':>14} {'current lake':>14}")
    # One line per total.
    for k in measured_then:
        print(f"  {k:<16} {measured_then[k]:>14} {again[k]:>14} {current[k]:>14}")
    cols_then, cols_now = then["columns"]["silver.entries"], now["columns"]["silver.entries"]
    print(f"  silver.entries columns then: {len(cols_then)}, now: {len(cols_now)}; "
          f"added since: {sorted(set(cols_now) - set(cols_then)) or 'none'}")
    # The old snapshot must give the old numbers, although the lake has moved on.
    same = again == measured_then
    print("TIME TRAVEL OK: the old snapshots give exactly the totals the report measured" if same
          else "TIME TRAVEL FAILED: the old snapshots no longer give the report's totals")
    return 0 if same else 1


# The commands: run, bronze, selftest, show, timetravel.
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hawk lake", description="Spark + Iceberg lakehouse jobs (Phases 7-8)")
    ap.add_argument("job", choices=["run", "bronze", "selftest", "show", "timetravel"])
    ap.add_argument("report", nargs="?", type=Path, help="for timetravel: a prove report JSON file")
    args = ap.parse_args(argv)
    # Run the Spark job in Docker.
    if args.job in ("run", "bronze"):
        try:
            s = runner.run_lake({"HAWK_LAKE_LAYERS": "bronze"} if args.job == "bronze" else None)
        except runner.LakeJobFailed as ex:
            print(f"FAILED: {ex}")
            return 1
        quality_ok = print_quality(s)
        print(json.dumps({k: v for k, v in s.items() if k != "silver"}, indent=2))
        if "silver" in s:
            print(json.dumps({k: v for k, v in s["silver"].items() if k != "quality"}, indent=2, default=str))
        print("QUALITY: every check passed" if quality_ok else "QUALITY: at least one check FAILED")
        return 0 if quality_ok else 1
    if args.job == "selftest":
        ok, table = runner.selftest()
        print(table)
        return 0 if ok else 1
    if args.job == "timetravel":
        if args.report is None:
            ap.error("timetravel needs a prove report file")
        return timetravel(args.report)
    from hawk.prove import lakeread  # The judge's own reader: shows what prove will see.
    # show: print what is in the tables.
    tables = lakeread.read_bronze()
    print(f"bronze snapshot {tables['bronze_snapshot']}: {len(tables['bronze'])} messages")
    print(f"dlq    snapshot {tables['dlq_snapshot']}: {len(tables['dlq'])} poison messages")
    for reason, n in Counter(d.reject_reason for d in tables["dlq"]).most_common():
        print(f"  {n:6}  {reason}")
    sg = lakeread.read_silver_gold()
    # One line for each silver and gold table.
    for name, sid in sg["snapshots"].items():
        key = {"silver.entries": "silver_entries", "silver.payment_events": "silver_payment_events",
               "silver.payments": "silver_payments", "gold.daily_account_movement": "gold_movement",
               "gold.daily_money_flow": "gold_flow", "gold.daily_payments": "gold_payments"}[name]
        print(f"{name:<29} snapshot {sid}: {len(sg[key])} rows")
    print(f"silver.entries columns: {', '.join(sg['columns']['silver.entries'])}")
    for p in tables["problems"] + sg["problems"]:
        print(f"  PROBLEM: {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
