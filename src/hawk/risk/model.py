"""model.py - the learned detector: LightGBM trees, with the top 3 reasons for every alert (Phase 10).

What this file does: trains on the past, stops when the validation days stop improving, explains a score.
Who uses it: compare.py (fair test against the rules) and worker.py (live scoring).
CAREFUL (delayed labels): training sees only complaints that had ARRIVED by the end of the training days.
  A mule nobody has reported yet is trained as "honest", exactly as it would be in a real bank.
Safe to change: PARAMS (CHANGE ME), then run `hawk risk compare`. Never tune on the test days.
"""

from __future__ import annotations

import lightgbm as lgb
import numpy as np

from hawk.risk.dataset import Table, split
from hawk.risk.simulate import DAY, START, TRAIN_END, VAL_END

PARAMS = {  # CHANGE ME: ordinary starting values, chosen before any result was seen and not tuned since.
    "objective": "binary", "metric": "average_precision", "learning_rate": 0.05, "num_leaves": 31,
    "min_data_in_leaf": 50, "feature_fraction": 0.8, "bagging_fraction": 0.8, "bagging_freq": 1,
    "seed": 7, "deterministic": True, "force_row_wise": True, "num_threads": 4, "verbosity": -1,
}

WORDS = {  # Feature -> what an investigator reads. {} is the value.
    "in_n_24h": "{:.0f} payments came in today", "out_n_24h": "{:.0f} payments went out today",
    "in_paise_24h": "Rs {:,.0f} came in today", "out_paise_24h": "Rs {:,.0f} went out today",
    "n_1h": "{:.0f} payments in the last hour", "paise_1h": "Rs {:,.0f} moved in the last hour",
    "quick_paise": "Rs {:,.0f} left within 30 minutes of arriving", "quick_share": "{:.0%} of today's money left within 30 minutes",
    "kept_share": "it kept only {:.0%} of today's incoming money", "latest_paise": "latest payment is Rs {:,.0f}",
    "latest_vs_usual": "latest payment is {:.1f} times its usual size", "age_days": "the account is {:.0f} days old",
    "quiet_days": "it was silent for {:.0f} days before today", "past_n": "only {:.0f} earlier payments are known",
    "hour": "it is {:.0f}:00 in India", "senders_24h": "{:.0f} different payers today",
    "receivers_24h": "{:.0f} different receivers today", "new_senders_24h": "{:.0f} first-time payers today",
    "new_receivers_24h": "{:.0f} first-time receivers today", "to_other_banks_24h": "{:.0f} payments to other banks today",
    "near_limit_24h": "{:.0f} payments just under the Rs 10,000 limit",
    "g_fan_in": "{:.0f} customers paid it in 3 days", "g_fan_out": "it paid {:.0f} customers in 3 days",
    "g_two_hop": "its money reaches {:.0f} accounts in two steps", "g_ring": "it sits in a money loop of {:.0f} accounts",
    "g_component": "it belongs to a group of {:.0f} accounts moving large sums",
    "g_pass": "{:.0%} of its 3-day money was passed on", "g_neighbour_pass": "a linked account passed on {:.0%} of its money",
}


def train(t: Table, X: np.ndarray, names: list[str]) -> lgb.Booster:
    """X may have more columns than t.X (the graph features of Phase 11)."""
    rows = split(t)
    # X = the numbers, second = the answers we know at that time.
    past = lgb.Dataset(X[rows["train"]], t.known(START + TRAIN_END * DAY)[rows["train"]], feature_name=names)
    later = lgb.Dataset(X[rows["validation"]], t.known(START + VAL_END * DAY)[rows["validation"]], reference=past)
    # At most 500 trees; stop when 50 more bring no improvement.
    return lgb.train(PARAMS, past, 500, valid_sets=[later], callbacks=[lgb.early_stopping(50, verbose=False)])


def explain(model: lgb.Booster, row: np.ndarray, top: int = 3) -> list[str]:
    """The features that pushed THIS score up most. pred_contrib = exact SHAP values: each feature's share of the score."""
    # How much did each feature push this score up or down?
    push = model.predict(row.reshape(1, -1), pred_contrib=True)[0][:-1]  # The last number is the average score, not a feature.
    names = model.feature_name()
    # The three strongest that pushed it up.
    best = [i for i in np.argsort(-push)[:top] if push[i] > 0]
    # Put the value into the sentence. Paise are shown as rupees.
    return [WORDS[names[i]].format(row[i] / 100 if "paise" in names[i] else row[i]) for i in best]
