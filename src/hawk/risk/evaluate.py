"""evaluate.py - scores any detector the same way, so rules and models can be compared fairly (Phase 9).

What this file does: takes one score per table row and measures it on the test days.
The unit is an ACCOUNT-DAY (one customer on one day, using that day's highest score), because an
  investigator opens an account, not a payment.
How the alarm level is chosen: on the VALIDATION days, the lowest level that alarms on at most 1% of
  account-days not reported as fraud. Then it is used unchanged on the test days.
CAREFUL: the only file that may look at the hidden truth.
"""

from __future__ import annotations

import numpy as np

from hawk.risk.dataset import Table, split
from hawk.risk.simulate import HOUR, HELD_OUT, START, DAY, VAL_END, World

FALSE_ALARMS = 0.01  # The bank accepts bothering 1 honest account-day in 100.
TOP = 100  # How many alerts the investigators can read in the test period.


def by_account_day(t: Table, score: np.ndarray, rows: np.ndarray, label: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(highest score, 1 if any row is labelled, attack id) per account-day."""
    keys = np.char.add(t.account[rows].astype(str), np.char.add("@", t.day[rows].astype(str)))
    _, group = np.unique(keys, return_inverse=True)
    n = group.max() + 1
    top, lab, attack = np.full(n, -np.inf), np.zeros(n, dtype=int), np.full(n, -1)
    np.maximum.at(top, group, score[rows])
    np.maximum.at(lab, group, label[rows])
    np.maximum.at(attack, group, t.attack[rows])
    return top, lab, attack


def alarm_level(t: Table, score: np.ndarray) -> float:
    """The lowest score that keeps false alarms at or under 1% on the validation days."""
    test_starts = START + VAL_END * DAY
    top, fraud, _ = by_account_day(t, score, split(t)["validation"], t.known(test_starts))
    honest = np.sort(top[fraud == 0])
    levels = np.unique(honest)
    share = 1 - np.searchsorted(honest, levels, side="left") / len(honest)  # Share of honest days scoring >= level.
    ok = levels[share <= FALSE_ALARMS]
    return float(ok[0]) if len(ok) else float(np.nextafter(levels[-1], np.inf))


def pr_auc(score: np.ndarray, truth: np.ndarray) -> float:
    """Average precision: 1 = every fraud ranked above every honest day; the fraud share = random guessing."""
    order = np.argsort(-score, kind="stable")
    levels, truth = score[order], truth[order]
    hits, seen = np.cumsum(truth), np.arange(1, len(truth) + 1)
    last = np.r_[levels[1:] != levels[:-1], True]  # Ties count as one step, so their order cannot flatter anyone.
    recall, precision = hits[last] / truth.sum(), hits[last] / seen[last]
    return float(np.sum(np.diff(np.r_[0, recall]) * precision))


def evaluate(world: World, t: Table, score: np.ndarray) -> dict:
    level = alarm_level(t, score)
    rows = split(t)["test"]
    top, fraud, attack = by_account_day(t, score, rows, t.truth)
    alarm = top >= level
    pattern = np.array([world.attacks[a].pattern if a >= 0 else "" for a in attack])
    best = np.argsort(-top, kind="stable")[:TOP]
    result = {
        "alarm_level": round(level, 4),
        "recall": float(alarm[fraud == 1].mean()), "false_alarms": float(alarm[fraud == 0].mean()),
        "pr_auc": pr_auc(top, fraud), f"precision_top_{TOP}": float(fraud[best].mean()),
        "recall_by_pattern": {p: float(alarm[pattern == p].mean()) for p in sorted(set(pattern) - {""})},
        "recall_held_out": float(alarm[np.isin(pattern, HELD_OUT)].mean()),
        "recall_known_patterns": float(alarm[(fraud == 1) & ~np.isin(pattern, HELD_OUT)].mean()),
    }
    # Per attack: was anybody in it caught, how fast, and how much money left before a block could stop it?
    first_alarm: dict[tuple[str, int], float] = {}
    for i in np.flatnonzero(rows & (score >= level) & (t.truth == 1)):
        first_alarm.setdefault((t.account[i], t.attack[i]), t.ts[i])
    caught, hours, left, stopped = 0, [], 0, 0
    tested = [a for a in world.attacks if min(world.payments[p].ts for p in a.payments) >= START + VAL_END * DAY]
    for a in tested:
        alarms = [ts for (_, attack_id), ts in first_alarm.items() if attack_id == a.id]
        if alarms:
            caught += 1
            hours.append((min(alarms) - min(world.payments[p].ts for p in a.payments)) / HOUR)
        for p in (world.payments[i] for i in a.payments):
            if p.src in a.mules and p.dst not in a.mules:  # Stolen money leaving the ring.
                left += p.amount
                stopped += p.amount if p.ts > first_alarm.get((p.src, a.id), np.inf) else 0
    return result | {"attacks": len(tested), "attacks_caught": caught / len(tested),
                     "median_hours_to_detect": float(np.median(hours)) if hours else None,
                     "money_a_block_would_stop": stopped / left}
