"""compare.py - the fair fight: rules vs LightGBM vs LightGBM with graph vs GNN (Phases 10-11).

All four see the same past, get the same 1% false-alarm budget and are judged on the same later days.
Writes data/risk/compare.json, data/risk/model.txt (the model the live worker loads) and an MLflow record.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

# numpy = fast maths on whole columns of numbers.
import numpy as np

from hawk.risk.dataset import CACHE, LOCK, Table
from hawk.risk.evaluate import evaluate
from hawk.risk.graph import NAMES, graph_features
from hawk.risk.model import PARAMS, train
from hawk.risk.rules import judge
from hawk.risk.simulate import World


def rules_score(t: Table) -> np.ndarray:
    """The rules' score, plus a tiny extra for the money moved that day.
    Why the extra: the rules give only a few different scores, so thousands of rows tie. Without a tie-breaker
    the alarm level must jump from 0.1% false alarms straight past 1%, and the rules look worse than they are."""
    # Money in plus money out of that day.
    money = t.X[:, t.names.index("in_paise_24h")] + t.X[:, t.names.index("out_paise_24h")]
    return np.array([judge(dict(zip(t.names, row)))[0] for row in t.X.tolist()]) + 0.001 * np.log10(1 + money)


def keep_gnn(gnn: dict, best_trees: dict) -> bool:
    """Decided BEFORE the first run: the GNN is slower and harder to explain, so it stays only if it
    catches more on the later days, both overall and on the attack patterns nobody trained on."""
    return gnn["recall"] > best_trees["recall"] and gnn["recall_held_out"] > best_trees["recall_held_out"]


def compare(world: World, t: Table) -> dict:
    from hawk.risk.gnn import gnn_score  # Imported here: torch is slow to load and only this needs it.

    # hstack puts the graph columns next to the normal ones.
    both, names = np.hstack([t.X, graph_features(world, t)]), t.names + NAMES
    # Train two models: without and with the graph.
    plain, with_graph = train(t, t.X, t.names), train(t, both, names)
    # Judge all four in exactly the same way.
    results = {
        "rules": evaluate(world, t, rules_score(t)),
        "LightGBM": evaluate(world, t, plain.predict(t.X)),
        "LightGBM + graph": evaluate(world, t, with_graph.predict(both)),
        "GNN": evaluate(world, t, gnn_score(world, t)),
    }
    # The live worker loads the better tree model. Which one is decided by PR-AUC on the VALIDATION days, not the test days.
    better = with_graph if with_graph.best_score["valid_0"]["average_precision"] > plain.best_score["valid_0"]["average_precision"] else plain
    # The alarm level belongs to the model that will be used live.
    level = results["LightGBM + graph" if better is with_graph else "LightGBM"]["alarm_level"]
    CACHE.mkdir(parents=True, exist_ok=True)
    # Save the winner. The live worker loads this file.
    better.save_model(CACHE / "model.txt")
    # The better of the two tree models, as the opponent for the GNN.
    trees = max((results["LightGBM"], results["LightGBM + graph"]), key=lambda r: r["recall"])
    # Everything in one report, with the fingerprint of the data it was measured on.
    report = {"results": results, "live_model": "LightGBM + graph" if better is with_graph else "LightGBM", "alarm_level": level,
              "keep_gnn": keep_gnn(results["GNN"], trees), "data": json.loads(LOCK.read_text())["fingerprint"]}
    (CACHE / "compare.json").write_text(json.dumps(report, indent=2))
    remember(results)
    return report


def remember(results: dict) -> None:
    """One MLflow run per detector, so old and new experiments can be compared later (`MLFLOW_ALLOW_FILE_STORE=true uvx mlflow ui --backend-store-uri data/mlruns`)."""
    # MLflow now prefers a database, which needs the full (large) package. Plain files are enough for one person.
    os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")  # shortcut: files; move to sqlite if several people log runs.
    import mlflow

    # Where MLflow keeps its files.
    mlflow.set_tracking_uri((Path.cwd() / "data" / "mlruns").as_uri())
    mlflow.set_experiment("hawk-mules")
    for name, r in results.items():
        # One entry per detector: settings, numbers, and which data.
        with mlflow.start_run(run_name=name):
            mlflow.log_params(PARAMS if "LightGBM" in name else {})
            mlflow.log_metrics({k: v for k, v in r.items() if isinstance(v, (int, float))}
                               | {f"recall_{p}": v for p, v in r["recall_by_pattern"].items()})
            mlflow.set_tag("data", json.loads(LOCK.read_text())["fingerprint"])
