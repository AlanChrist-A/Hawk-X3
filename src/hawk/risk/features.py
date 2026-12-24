"""features.py - turns one account's payment history into numbers a rule or a model can judge (Phases 9-10).

What this file does: History remembers one account's payments; features(history, account, now) answers
  "what did this account look like at time now?".
Who uses it: rules.py, dataset.py (training) and worker.py (live). CAREFUL: all three must call THIS code.
  Two versions of a feature that differ a little is "training-serving skew": the model is trained on one
  thing and judged on another.
CAREFUL (leakage): features() reads only payments with ts <= now, even if History holds later ones.
  tests/risk/test_features.py adds future payments and checks that not one number moves.
Safe to change: add a feature = add one entry in the dict at the end. Then retrain.
"""

from __future__ import annotations

# bisect finds a place in a sorted list very fast, without looking at every item.
from bisect import bisect_left, bisect_right

from hawk.risk.simulate import DAY, HOUR, LIMIT, MIN, Account, Payment

QUICK = 30 * MIN  # Money that leaves within this time of arriving "passed through".


class History:
    """One account's payments, oldest first."""

    def __init__(self, records_from: float) -> None:
        self.records_from = records_from  # Our records start here. "No payment before that" does not mean the account was quiet.
        self.ts: list[float] = []
        self.rows: list[tuple[bool, int, str | None]] = []  # (money came in?, paise, the other side or None = another bank)
        self.total: list[int] = [0]  # total[i] = sum of the first i amounts, so any average is one subtraction.
        self.first_seen: dict[str, float] = {}  # When this account first dealt with each counterparty.

    def add(self, p: Payment, me: str) -> None:
        # Seen from this account: did the money come in or go out? Who is on the other side?
        came_in = p.dst == me
        other = p.src if came_in else p.dst
        at = bisect_right(self.ts, p.ts)  # Normally the end. Live events can arrive a little out of order.
        self.ts.insert(at, p.ts)
        self.rows.insert(at, (came_in, p.amount, other))
        # Everything after this place must grow by the new amount.
        self.total[at + 1:] = [t + p.amount for t in self.total[at:]]
        # Remember the first time we met this person.
        if other:
            self.first_seen[other] = min(p.ts, self.first_seen.get(other, p.ts))


def passed_through(day: list[tuple[float, bool, int]]) -> tuple[float, float]:
    """How much of one day's money left within QUICK of arriving. day = (ts, came in?, paise), oldest first.
    The oldest money leaves first. Returns (those paise, their share of everything that came in)."""
    waiting: list[list[float]] = []  # [arrived at, paise still here]
    moved = came = 0.0
    # Walk through the day, oldest payment first.
    for ts, came_in, amount in day:
        # Money came in: it waits here.
        if came_in:
            waiting.append([ts, amount])
            came += amount
            continue
        # Money goes out: take it from the oldest waiting money.
        for w in waiting:
            if amount <= 0:
                break
            take = min(w[1], amount)
            # It stayed for less than 30 minutes: it only passed through.
            if ts - w[0] <= QUICK:
                moved += take
            w[1] -= take
            amount -= take
    return moved, moved / came if came else 0.0


def features(h: History, account: Account, now: float) -> dict[str, float]:
    """Every number is about the account at `now`. The newest payment (at `now`) is included."""
    end = bisect_right(h.ts, now)  # CAREFUL: the leakage guard. Nothing at or after index `end` may be read.
    # Where do the last 24 hours and the last hour begin?
    d0, h0 = bisect_left(h.ts, now - DAY, 0, end), bisect_left(h.ts, now - HOUR, 0, end)
    day = h.rows[d0:end]
    # Split the day into money in and money out: (amount, other person).
    ins = [(a, o) for came_in, a, o in day if came_in]
    outs = [(a, o) for came_in, a, o in day if not came_in]
    in_paise, out_paise = sum(a for a, _ in ins), sum(a for a, _ in outs)
    # Different people, each counted once. None (another bank) is left out here.
    senders = {o for _, o in ins if o}
    receivers = {o for _, o in outs if o}
    is_new = lambda o: h.first_seen[o] >= now - DAY  # noqa: E731 - first met in the last 24 hours.
    quick, quick_share = passed_through([(t, r[0], r[1]) for t, r in zip(h.ts[d0:end], day)])
    latest = h.rows[end - 1][1] if end else 0
    usual = (h.total[d0] / d0) if d0 else 0.0  # Average payment BEFORE the last 24 hours.
    # When was the account last used before today?
    last_before = h.ts[d0 - 1] if d0 else max(account.opened, h.records_from)
    return {
        # Velocity: how much, how fast.
        "in_n_24h": len(ins), "out_n_24h": len(outs), "in_paise_24h": in_paise, "out_paise_24h": out_paise,
        "n_1h": end - h0, "paise_1h": h.total[end] - h.total[h0],
        # Pass-through: does money stay here?
        "quick_paise": quick, "quick_share": quick_share,
        "kept_share": max(0.0, 1 - out_paise / in_paise) if in_paise else 1.0,
        # Behaviour: is this normal for this account?
        "latest_paise": latest, "latest_vs_usual": latest / usual if usual else -1.0,  # -1 = no past to compare with.
        "age_days": max(0.0, (now - account.opened) / DAY), "quiet_days": max(0.0, (now - DAY - last_before) / DAY),
        "past_n": d0, "hour": (now + 5.5 * HOUR) % DAY / HOUR,  # India time.
        # Counterparties: who is on the other side?
        "senders_24h": len(senders) + sum(1 for _, o in ins if not o),  # Every payment from another bank counts as a new person.
        "receivers_24h": len(receivers),
        "new_senders_24h": sum(map(is_new, senders)), "new_receivers_24h": sum(map(is_new, receivers)),
        "to_other_banks_24h": sum(1 for _, o in outs if not o),
        "near_limit_24h": sum(1 for _, a, _ in day if 0.8 * LIMIT <= a < LIMIT),
    }
