"""hawk risk - the money-mule detector's commands (Phases 9-12).

  hawk risk lock      fix the simulated bank, the time split and the held-out patterns (once, before modelling)
  hawk risk rules     measure the rules baseline on the test days
  hawk risk compare   rules vs LightGBM vs LightGBM + graph vs GNN; saves the live model
Reports go to data/risk/.
"""

from __future__ import annotations

import argparse
import json

from hawk.risk import compare, dataset
from hawk.risk.evaluate import evaluate


# Prints one result, percentages for the patterns.
def show(name: str, r: dict) -> None:
    print(f"\n{name}")
    for k, v in r.items():
        if isinstance(v, dict):
            print(f"  {k}: " + ", ".join(f"{p} {x:.0%}" for p, x in v.items()))
        else:
            print(f"  {k}: {v if v is None or isinstance(v, int) else format(v, '.3f')}")


def main(argv: list[str] | None = None) -> int:
    # Which job? argparse refuses anything else.
    ap = argparse.ArgumentParser(prog="hawk risk", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job", choices=["lock", "rules", "compare"])
    job = ap.parse_args(argv).job
    # Fix the data once.
    if job == "lock":
        dataset.write_lock()
        print(dataset.LOCK.read_text())
        return 0
    # The agreed data, and the table made from it.
    world = dataset.locked_world()
    t = dataset.table(world)
    # The big comparison.
    if job == "compare":
        report = compare.compare(world, t)
        for name, r in report["results"].items():
            show(name, r)
        print(f"\nlive model: {report['live_model']}, alarm level {report['alarm_level']}; keep the GNN: {report['keep_gnn']}")
        return 0
    # Otherwise: only the rules.
    result = evaluate(world, t, compare.rules_score(t))
    show("rules, test days 45-59", result)
    (dataset.CACHE / "rules.json").write_text(json.dumps(result, indent=2))
    return 0
