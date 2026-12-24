"""test_models.py - the learned detectors: the graph, the trees, the GNN (Phases 10-11).

Run: uv run --group risk pytest tests/risk/test_models.py -q   (a tiny bank, so it takes seconds)
"""

import numpy as np
import pytest

from hawk.risk import dataset, model
from hawk.risk.compare import keep_gnn, rules_score
from hawk.risk.evaluate import FALSE_ALARMS, alarm_level, by_account_day, evaluate
from hawk.risk.graph import DELAY, NAMES, graph_features, snapshot, walk
from hawk.risk.simulate import START, VAL_END, DAY, Payment, simulate


@pytest.fixture(scope="module")
def small():
    world = simulate(3, customers=300, merchants=20)
    return world, dataset.build(world)


def paid(*links):
    return [Payment(i, START + i, "ON_US", a, b, rupees * 100) for i, (a, b, rupees) in enumerate(links)]


def test_snapshot_sees_a_money_loop_and_ignores_small_change():
    seen = snapshot(paid(("A", "B", 9_000), ("B", "C", 9_000), ("C", "A", 9_000), ("C", "D", 100), ("D", "C", 100)), set("ABCD"))
    a, d = dict(zip(NAMES, seen["A"])), dict(zip(NAMES, seen["D"]))
    assert (a["g_ring"], a["g_component"], a["g_fan_in"], a["g_fan_out"], a["g_two_hop"], a["g_pass"]) == (3, 3, 1, 1, 2, 1.0)
    assert (d["g_ring"], d["g_component"]) == (1, 1)  # 100 rupees back and forth between friends is not a ring.


def test_no_row_uses_a_snapshot_before_it_was_available(small):
    world, t = small
    used = 0
    for rows, window in walk(world, t):
        if window:
            assert window[-1].ts + DELAY <= t.ts[rows.start]
        used += rows.stop - rows.start
    assert used == (t.ts >= START + DELAY).sum()  # And every row got exactly one snapshot.


def test_the_alarm_level_keeps_false_alarms_inside_the_budget(small):
    _, t = small
    score = np.random.default_rng(1).random(len(t.ts)).round(3)
    level = alarm_level(t, score)
    top, fraud, _ = by_account_day(t, score, dataset.split(t)["validation"], t.known(START + VAL_END * DAY))
    honest = top[fraud == 0]
    assert (honest >= level).mean() <= FALSE_ALARMS < (honest >= level - 0.001).mean()  # One step lower would break it.


def test_training_does_not_see_the_test_days(small):
    """Change every number and label after day 45: the trained model must stay exactly the same."""
    _, t = small
    before = model.train(t, t.X, t.names).model_to_string()
    X, reported = t.X.copy(), t.reported_at.copy()
    X[t.day >= VAL_END] = 123
    reported[t.day >= VAL_END] = 0
    changed = dataset.Table(t.names, X, t.payment, t.account, t.ts, 1 - t.truth, t.attack, reported)
    assert model.train(changed, X, t.names).model_to_string() == before


def test_every_feature_can_be_explained_in_words(small):
    world, t = small
    assert set(model.WORDS) == set(t.names) | set(NAMES)
    X = np.hstack([t.X, graph_features(world, t)])
    trees = model.train(t, X, t.names + NAMES)
    reasons = model.explain(trees, X[int(np.argmax(trees.predict(X)))])
    assert 1 <= len(reasons) <= 3 and all("{" not in r for r in reasons)


def test_evaluation_of_a_perfect_and_a_blind_detector(small):
    world, t = small
    perfect, blind = evaluate(world, t, t.truth.astype(float)), evaluate(world, t, np.zeros(len(t.ts)))
    assert (perfect["recall"], perfect["false_alarms"], perfect["pr_auc"]) == (1, 0, 1)
    assert blind["recall"] == 0 and blind["attacks_caught"] == 0
    assert 0 <= evaluate(world, t, rules_score(t))["recall"] <= 1


def test_the_gnn_must_win_twice_to_stay():
    trees = {"recall": 0.5, "recall_held_out": 0.3}
    assert keep_gnn({"recall": 0.6, "recall_held_out": 0.4}, trees)
    assert not keep_gnn({"recall": 0.6, "recall_held_out": 0.3}, trees)


def test_gnn_listens_to_neighbours_and_only_to_them():
    torch = pytest.importorskip("torch")
    from hawk.risk.gnn import Sage

    h = torch.tensor([[1.0], [3.0], [100.0]])
    assert Sage.average(h, torch.tensor([2, 2]), torch.tensor([0, 1]), 3).tolist() == [[0], [0], [2]]  # Node 2 hears nodes 0 and 1.


def test_a_slow_kafka_never_stops_the_worker():
    """Found by the load test: the lag question timed out and took the whole worker down."""
    from confluent_kafka import KafkaError, KafkaException

    from hawk.risk.worker import lag

    class Kafka:
        slow = False
        def assignment(self): return []
        def position(self, _): return [type("P", (), {"offset": 7}), type("P", (), {"offset": -1001})]  # -1001 = nothing read yet.
        def get_watermark_offsets(self, tp, timeout):
            if self.slow:
                raise KafkaException(KafkaError(KafkaError._TIMED_OUT))
            return 0, 10

    kafka = Kafka()
    assert lag(kafka) == 3 + 10
    kafka.slow = True
    assert lag(kafka) is None
