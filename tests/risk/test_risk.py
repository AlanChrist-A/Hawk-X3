"""test_risk.py - the promises that make the mule results believable (Phases 9-10).

Run: uv run --group risk pytest tests/risk -q   (no Docker needed)
"""

import json

import numpy as np
import pytest

from hawk.risk import dataset
from hawk.risk.evaluate import pr_auc
from hawk.risk.features import History, features, passed_through
from hawk.risk.rules import judge
from hawk.risk.simulate import DAY, HELD_OUT, HOUR, MIN, START, TRAIN_END, VAL_END, Account, Payment, day_of, simulate

# One normal customer, 100 days old.
ME = Account("C1", "CUSTOMER", START - 100 * DAY)


@pytest.fixture(scope="module")
# The full made-up world, built once.
def world():
    return simulate(json.loads(dataset.LOCK.read_text())["seed"])


# Short way to write a small payment story.
def book(*payments):
    """payments: (hours after START, src, dst, rupees)."""
    h = History(START)
    for i, (hours, src, dst, rupees) in enumerate(payments):
        h.add(Payment(i, START + hours * HOUR, "ON_US", src, dst, rupees * 100), "C1")
    return h


# The exam questions are fixed. If they changed, old and new results could not be compared.
def test_the_locked_data_split_and_held_out_patterns_did_not_change(world):
    lock = json.loads(dataset.LOCK.read_text())
    assert world.fingerprint() == lock["fingerprint"]
    assert (lock["train_days"], lock["validation_days"]) == ([0, TRAIN_END - 1], [TRAIN_END, VAL_END - 1])
    assert lock["held_out_patterns"] == list(HELD_OUT)


# Two kinds of attack are never shown in training. That tests if the model finds something new.
def test_held_out_attacks_happen_only_in_the_test_period(world):
    for a in world.attacks:
        if a.pattern in HELD_OUT:
            assert min(day_of(world.payments[p].ts) for p in a.payments) >= VAL_END


# "Dormant" means: nothing happened on this account for 28 days before.
def test_a_dormant_attack_starts_from_a_really_quiet_account(world):
    for a in (a for a in world.attacks if a.pattern == "dormant"):
        [mule] = a.mules
        start = min(world.payments[p].ts for p in a.payments)
        assert not [p for p in world.payments if mule in (p.src, p.dst) and start - 28 * DAY < p.ts < start]


# Compute the numbers twice: once knowing everything, once knowing only the past. They must be the same.
def test_no_feature_uses_a_future_payment(world):
    """The leakage test: features at time T must be identical whether or not later payments are in the history."""
    busy = max((a for a in world.accounts.values() if a.kind == "CUSTOMER"),
               key=lambda a: sum(a.id in (p.src, p.dst) for p in world.payments[:20_000]))
    mine = [p for p in world.payments if busy.id in (p.src, p.dst)]
    everything, so_far = History(START), History(START)
    for p in mine:
        everything.add(p, busy.id)
    checked = 0
    for p, after in zip(mine, [*mine[1:], None]):
        so_far.add(p, busy.id)
        if after is None or after.ts > p.ts:
            assert features(everything, busy, p.ts) == features(so_far, busy, p.ts)
            checked += 1
    assert checked > 50


# A bank learns about fraud only when somebody complains. Training must respect that.
def test_the_bank_cannot_know_a_label_before_the_complaint():
    t = dataset.Table(["x"], np.zeros((3, 1)), *(np.arange(3) for _ in range(5)), np.array([10.0, 20.0, np.inf]))
    assert t.known(15).tolist() == [1, 0, 0]
    assert t.known(1e18).tolist() == [1, 1, 0]  # Never reported stays unknown forever.


# A mule passes money on at once. After 30 minutes it no longer counts.
def test_pass_through_counts_only_money_that_left_quickly():
    assert passed_through([(0, True, 100), (10 * MIN, False, 90)]) == (90, 0.9)
    assert passed_through([(0, True, 100), (31 * MIN, False, 90)]) == (0, 0)
    assert passed_through([(0, False, 50)]) == (0, 0)  # Own savings spent: nothing arrived, nothing passed through.
    assert passed_through([(0, True, 100), (40 * MIN, True, 60), (45 * MIN, False, 130)])[0] == 30  # Oldest leaves first.


# A small story, with the results worked out by hand.
def test_features_of_a_small_story():
    f = features(book((1, "A", "C1", 100), (30, "A", "C1", 500), (30.1, "B", "C1", 500), (30.2, "C1", None, 950)), ME, START + 30.2 * HOUR)
    assert (f["in_n_24h"], f["out_n_24h"], f["senders_24h"], f["new_senders_24h"]) == (2, 1, 2, 1)  # A was met before.
    assert f["quick_share"] == pytest.approx(0.95) and f["kept_share"] == pytest.approx(0.05)
    assert f["latest_vs_usual"] == pytest.approx(9.5) and f["past_n"] == 1


# The simple rules must catch a clear mule and leave a normal person alone.
def test_rules_explain_a_mule_and_leave_a_normal_day_alone():
    mule = book(*[(i / 20, f"V{i}", "C1", 2_000) for i in range(8)], (0.4, "C1", None, 15_500))
    score, reasons = judge(features(mule, ME, START + 0.4 * HOUR))
    assert score >= 0.8 and "many different people paid this account today" in reasons
    assert judge(features(book((9, "C1", "M1", 250), (13, "C1", "F", 400)), ME, START + 13 * HOUR)) == (0, [])


# The formula for the score, checked against results worked out by hand.
def test_pr_auc_matches_hand_worked_answers():
    assert pr_auc(np.array([4, 3, 2, 1.0]), np.array([1, 1, 0, 0])) == 1
    assert pr_auc(np.array([4, 3, 2, 1.0]), np.array([0, 1, 0, 1])) == pytest.approx(0.5)
    assert pr_auc(np.zeros(4), np.array([1, 0, 0, 0])) == 0.25  # All tied = guessing.
