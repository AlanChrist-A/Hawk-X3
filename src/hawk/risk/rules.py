"""rules.py - the rules baseline: seven plain "if" statements that spot mule behaviour (Phase 9).

Why rules first: they are fast, anyone can explain them, and a model that cannot beat them is not worth having.
What this file does: judge(features) returns a score from 0 to 1 and the reasons in plain words.
CAREFUL: the thresholds were written from the attack DESCRIPTIONS in ARCHITECTURE.md 12.1, then left alone.
  They were never tuned on the test days.
Safe to change: the numbers marked CHANGE ME, but then re-run `hawk risk compare`.
"""

from __future__ import annotations

RUPEES = 100  # Paise in a rupee.

# (weight, reason, test). The weights only order the alerts: more and stronger signs = higher score.
RULES = [
    (0.30, "many different people paid this account today", lambda f: f["senders_24h"] >= 7),  # CHANGE ME
    (0.30, "most of today's money left within 30 minutes of arriving",
     lambda f: f["quick_share"] >= 0.7 and f["quick_paise"] >= 5_000 * RUPEES),  # CHANGE ME
    (0.25, "almost nothing of a large amount was kept",
     lambda f: f["kept_share"] <= 0.15 and f["in_paise_24h"] >= 10_000 * RUPEES),  # CHANGE ME
    (0.35, "many payments just below the 10,000 rupee limit", lambda f: f["near_limit_24h"] >= 3),  # CHANGE ME
    (0.25, "a quiet account suddenly became busy",
     lambda f: f["quiet_days"] >= 30 and f["past_n"] > 0 and f["in_n_24h"] + f["out_n_24h"] >= 4),  # CHANGE ME
    (0.15, "a new account is moving large amounts",
     lambda f: f["age_days"] <= 45 and f["in_paise_24h"] + f["out_paise_24h"] >= 20_000 * RUPEES),  # CHANGE ME
    (0.10, "money goes to several people it never paid before", lambda f: f["new_receivers_24h"] >= 4),  # CHANGE ME
]


def judge(f: dict[str, float]) -> tuple[float, list[str]]:
    """(score from 0 to 1, the reasons, strongest first)."""
    # All rules that fit, strongest first. The score is their sum, but never more than 1.
    hits = sorted(((w, reason) for w, reason, test in RULES if test(f)), reverse=True)
    return min(1.0, sum(w for w, _ in hits)), [reason for _, reason in hits]
