"""simulate.py - invents 60 days of bank traffic with money-mule attacks hidden inside (Phase 9).

A money mule is an account that receives stolen money and quickly passes it on.
What this file does: makes accounts, honest payments and six kinds of attack, all from one random seed,
  so the same seed always gives the same bank. Times are SIMULATED: the real ledger stamps payments with
  the real clock, so it cannot hold weeks of history made in a second.
Who uses it: dataset.py (training and testing) and the live demo (Phase 12: the warm-up history).
A Payment has only what the bank's own event `payment.state.changed` carries (see schemas/events), so the
  same feature code can read simulated history and live events.
CAREFUL: honest people here also do mule-like things (split bills, small shops, salary then rent, savings
  circles, coming back after months). Without them the attacks would be silly-easy to spot.
CAREFUL: we wrote these attacks ourselves. Good results prove the method, not real-world fraud detection.
Not simulated: balances (an account may "spend" more than it holds). No feature uses a balance.
Safe to change: nothing here after lock.json was written, or the comparison between models is no longer
  fair (tests/risk/test_simulate.py checks the fingerprint).
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field
from typing import NamedTuple

MIN, HOUR, DAY = 60, 3600, 86_400
START = 1_790_793_000  # 2026-10-01 00:00 in India, as Unix seconds.
DAYS = 60
LIMIT = 1_000_000  # 10,000 rupees in paise: the reporting limit that smurfing stays just below.

TRAIN_PATTERNS = ("fan_in", "pass_through", "layering", "smurfing")
HELD_OUT = ("circular", "dormant")  # CAREFUL: never in training. They test whether we catch something NEW.
TRAIN_END, VAL_END = 35, 45  # Days 0-34 train, 35-44 validation, 45-59 test. Held-out attacks: test days only.


class Payment(NamedTuple):
    id: int  # In time order: a smaller id never happened later.
    ts: float  # Unix seconds.
    type: str  # ON_US (both sides ours), OUTWARD (to another bank), INWARD (from another bank).
    src: str | None  # None = the other bank's customer; the real event does not name them either.
    dst: str | None
    amount: int  # Paise.


class Account(NamedTuple):
    id: str
    kind: str  # CUSTOMER or MERCHANT.
    opened: float


@dataclass
class Attack:
    id: int
    pattern: str
    mules: set[str]
    payments: set[int] = field(default_factory=set)  # Payment ids. Filled after sorting by time.


@dataclass
class World:
    accounts: dict[str, Account]
    payments: list[Payment]
    attacks: list[Attack]  # The hidden truth. Only evaluate.py may read it.

    def fingerprint(self) -> str:
        """One hash of everything, so a changed simulator cannot go unnoticed."""
        # Feed every account, payment and attack into one hash. One changed paisa changes the whole hash.
        h = hashlib.sha256()
        for part in (*self.accounts.values(), *self.payments, *((a.id, a.pattern, sorted(a.payments)) for a in self.attacks)):
            h.update(repr(tuple(part)).encode())
        return h.hexdigest()


def simulate(seed: int = 7, customers: int = 2500, merchants: int = 60) -> World:
    # CAREFUL: every random choice must use rng. Python's own random would break the fingerprint.
    rng = random.Random(seed)
    end = START + DAYS * DAY
    raw: list[tuple] = []  # (ts, type, src, dst, amount, attack id or None)

    def pay(ts: float, src: str | None, dst: str | None, amount: float, attack: int | None = None) -> None:
        # An account that is not open yet can neither pay nor be paid.
        # Keep only payments inside the 60 days.
        if START <= ts < end and src != dst and all(accounts[a].opened <= ts for a in (src, dst) if a):
            kind = "ON_US" if src and dst else ("OUTWARD" if src else "INWARD")
            raw.append((ts, kind, src, dst, max(100, int(amount)), attack))

    def rupees(median: float, spread: float = 0.9) -> float:
        """A skewed random amount in paise: mostly near the median, sometimes much bigger."""
        return rng.lognormvariate(0, spread) * median * 100

    def daytime(day: int) -> float:
        """A moment on that day; people mostly pay between 8 and 23."""
        return START + day * DAY + min(max(rng.gauss(15.5, 4), 0), 23.99) * HOUR

    # ---- Accounts. Most are old; some open during the 60 days, as in a real bank.
    accounts = {f"M{i:03}": Account(f"M{i:03}", "MERCHANT", START - rng.uniform(100, 900) * DAY) for i in range(merchants)}
    people = [f"C{i:04}" for i in range(customers)]
    for c in people:
        # 15% are new customers.
        new = rng.random() < 0.15
        accounts[c] = Account(c, "CUSTOMER", START + (rng.uniform(-30, 50) if new else -rng.uniform(60, 900)) * DAY)
    shops = [m for m in accounts if m[0] == "M"]

    # ---- Honest life.
    sleepers = set(rng.sample([c for c in people if accounts[c].opened < START - 40 * DAY], customers // 12))
    sellers = set(rng.sample(people, customers // 30))  # Home bakers, tutors: many payers, money swept out daily.
    renters = set(rng.sample(people, customers // 5))  # Their rent is just under the 10,000 rupee limit.
    # The life of each customer, day by day.
    for c in people:
        # The first day they can pay.
        first = max(0, int((accounts[c].opened - START) / DAY) + 1)
        # Their friends, and the shops they like.
        friends, favourites = rng.sample(people, rng.randint(3, 9)), rng.sample(shops, rng.randint(3, 8))
        rate = min(rng.lognormvariate(-0.1, 0.6), 5)  # Payments per day.
        # When the salary comes, and how much.
        payday, salary = rng.randint(0, 6), rupees(32_000, 0.5)
        earns = rng.random() < 0.6
        quiet_from = rng.randint(1, 9) if c in sleepers else DAYS  # Then silent for a month or more.
        wakes = rng.randint(quiet_from + 32, DAYS + 25) if c in sleepers else 0
        # From the first day to the last.
        for d in range(first, DAYS):
            # Asleep: nothing happens.
            if quiet_from <= d < wakes:
                continue
            if d == wakes:  # Honest return: back from abroad, moves some savings.
                t = daytime(d)
                pay(t, None, c, rupees(20_000))
                for _ in range(rng.randint(1, 4)):
                    pay(t + rng.uniform(0.1, 20) * HOUR, c, rng.choice([None, None, *favourites]), rupees(5_000))
            # How many ordinary payments today. rate 1.3 = one payment, and a second one on 30% of the days.
            n = int(rate) + (rng.random() < rate % 1)
            if rng.random() < 0.015:
                n += rng.randint(5, 12)  # A shopping day or a festival.
            for _ in range(n):
                t, r = daytime(d), rng.random()
                # Shop, person, other bank, or money coming in.
                if r < 0.52:
                    pay(t, c, rng.choice(favourites if rng.random() < 0.8 else shops), rupees(260))
                elif r < 0.75:
                    pay(t, c, rng.choice(friends if rng.random() < 0.85 else people), rupees(600))
                elif r < 0.9:
                    pay(t, c, None, rupees(900, 1.1))
                else:
                    pay(t, None, c, rupees(1_200, 1.1))
            # Salary, once every 30 days.
            if earns and d % 30 == payday:
                t = START + d * DAY + rng.uniform(6, 12) * HOUR
                pay(t, None, c, salary)
                if rng.random() < 0.35:  # Salary in, rent and family money out within minutes: honest pass-through.
                    for share in (rng.uniform(0.3, 0.5), rng.uniform(0.15, 0.45)):
                        pay(t + rng.uniform(2, 60) * MIN, c, rng.choice([None, friends[0]]), salary * share)
            # Honest big money (added for lock 2, see Decision 0011). Without it, "a large sum arrived" alone meant "mule".
            if d == first and accounts[c].opened > START or rng.random() < 0.03:  # Funding a new account, a loan, a sold bike.
                t, big = daytime(d), rupees(18_000, 0.8)
                pay(t, rng.choice([None, None, *friends]), c, big)
                if rng.random() < 0.5:  # And often most of it goes straight on: to the dealer, or an own account elsewhere.
                    for _ in range(k := rng.randint(1, 3)):
                        pay(t + rng.uniform(0.05, 24) * HOUR, c, rng.choice([None, None, rng.choice(people)]), big * rng.uniform(0.5, 1) / k)
            # Rent, just under the limit. Looks like smurfing, but is honest.
            if c in renters and d % 30 == payday:
                pay(daytime(d), c, None, LIMIT * rng.uniform(0.8, 0.999))
            if rng.random() < 0.002:  # A big bill paid in parts, because the payment app has a limit.
                t = daytime(d)
                for _ in range(rng.randint(3, 7)):
                    pay(t + rng.uniform(0, 3) * HOUR, c, None, LIMIT * rng.uniform(0.85, 0.999))
            # Small sellers: many payers, and in the evening the money goes to their own account elsewhere.
            if c in sellers and rng.random() < 0.8:
                t, total = daytime(d), 0.0
                for _ in range(rng.randint(4, 16)):
                    a = rupees(450)
                    total += a
                    pay(t + rng.uniform(-5, 5) * HOUR, rng.choice([None, *rng.sample(people, 3)]), c, a)
                pay(t + rng.uniform(5, 7) * HOUR, c, None, total * rng.uniform(0.7, 1))
            if rng.random() < 0.006:  # Bill splitting: many friends pay one person, who pays the restaurant.
                t, total = daytime(d), 0.0
                for f in rng.sample(people, rng.randint(5, 14)):
                    a = rupees(900, 0.4)
                    total += a
                    pay(t + rng.uniform(0, 3) * HOUR, f, c, a)
                pay(t + rng.uniform(0.2, 5) * HOUR, c, rng.choice([None, rng.choice(shops)]), total)
    for _ in range(customers // 60):  # Savings circles: everyone pays this week's winner. Honest money loops.
        group, each = rng.sample(people, rng.randint(4, 8)), rupees(3_000, 0.5)
        for week, winner in enumerate(group):
            t = daytime(min(week * 7 + rng.randint(0, 6), DAYS - 1))
            for g in group:
                pay(t + rng.uniform(0, 10) * HOUR, g, winner, each)

    # ---- Attacks.
    attacks: list[Attack] = []
    asleep = sorted(sleepers)  # CAREFUL: sorted, because a set's order changes from one Python run to the next.
    rng.shuffle(asleep)
    used: set[str] = set()

    def recruit(n: int, day: int) -> list[str]:
        """n mule accounts: some opened for the job, some real customers who sold or lent their account."""
        # Until we have enough mules.
        out = []
        while len(out) < n:
            # Half of them: a new account, opened for this job.
            if rng.random() < 0.5:
                c = f"C{customers + len(used):04}"
                accounts[c] = Account(c, "CUSTOMER", START + (day - rng.uniform(1, 45)) * DAY)
                for _ in range(rng.randint(0, 8)):  # A little normal use first, to look alive.
                    pay(rng.uniform(accounts[c].opened, START + day * DAY), c, rng.choice(shops), rupees(200))
            # The other half: an existing customer, not used before.
            else:
                c = rng.choice(people)
                if c in used or c in sleepers or accounts[c].opened > START + day * DAY:
                    continue
            used.add(c)
            out.append(c)
        return out

    def attack(pattern: str, day: int) -> None:
        # A new attack with the next number.
        a = Attack(len(attacks), pattern, set())
        attacks.append(a)
        t = daytime(day)

        # Two small helpers, so that every payment of an attack carries its number.
        def steal(ts: float, mule: str, amount: float) -> None:
            """A victim pays the mule: one of our customers or someone at another bank."""
            pay(ts, rng.choice(people) if rng.random() < 0.5 else None, mule, amount, a.id)

        def move(ts: float, src: str, dst: str | None, amount: float) -> None:
            pay(ts, src, dst, amount, a.id)

        # Fan-in: many victims pay one mule, who sends it out in a few parts.
        if pattern == "fan_in":
            [m] = mules = recruit(1, day)
            total, hours = 0.0, rng.uniform(1, 9)
            for _ in range(rng.randint(7, 25)):
                x = rupees(2_500, 0.8)
                total += x
                steal(t + rng.uniform(0, hours) * HOUR, m, x)
            for _ in range(k := rng.randint(1, 4)):
                move(t + (hours + rng.uniform(0.1, 10)) * HOUR, m, None, total * rng.uniform(0.8, 0.97) / k)
        # Pass-through: money comes in and is gone within half an hour.
        elif pattern == "pass_through":
            mules = recruit(rng.randint(1, 2), day)
            for _ in range(rng.randint(2, 5)):
                x, t = rupees(18_000, 0.7), t + rng.uniform(0.3, 6) * HOUR
                steal(t, mules[0], x)
                for _ in range(k := rng.randint(1, 3)):
                    move(t + rng.uniform(2, 28) * MIN, mules[0], rng.choice([None, mules[-1]]), x * rng.uniform(0.85, 0.99) / k)
        # Layering: mule -> mule -> mule -> another bank.
        elif pattern == "layering":
            mules = recruit(rng.randint(3, 6), day)
            for _ in range(rng.randint(1, 3)):
                x = rupees(30_000, 0.6)
                steal(t, mules[0], x)
                for src, dst in zip(mules, [*mules[1:], None]):
                    t, x = t + rng.uniform(3, 75) * MIN, x * rng.uniform(0.94, 0.99)
                    move(t, src, dst, x)
                t += rng.uniform(1, 12) * HOUR
        # Smurfing: one big sum, cut into many pieces just under the limit.
        elif pattern == "smurfing":
            mules = recruit(rng.randint(3, 7), day)
            n = rng.randint(10, 28)
            steal(t, mules[0], n * LIMIT * 0.95)
            for _ in range(n):
                move(t + rng.uniform(0.2, 20) * HOUR, mules[0], rng.choice([*mules[1:], None]), LIMIT * rng.uniform(0.82, 0.999))
        # Circular: the money goes round in a ring.
        elif pattern == "circular":
            mules = recruit(rng.randint(3, 6), day)
            x = rupees(25_000, 0.5)
            steal(t, mules[0], x)
            for _ in range(rng.randint(2, 4)):  # Round and round, to hide where it came from.
                for src, dst in zip(mules, [*mules[1:], mules[0]]):
                    t, x = t + rng.uniform(10, 200) * MIN, x * rng.uniform(0.95, 1.0)
                    move(t, src, dst, x)
            move(t + rng.uniform(5, 90) * MIN, mules[0], None, x)
        else:  # dormant: a long-quiet account suddenly moves a lot.
            mules = [asleep.pop()]
            # It must really have been quiet: drop any honest return inside the last 32 days.
            raw[:] = [r for r in raw if not (mules[0] in (r[2], r[3]) and START + (day - 32) * DAY <= r[0])]
            for _ in range(rng.randint(2, 5)):
                steal(t + rng.uniform(0, 6) * HOUR, mules[0], rupees(12_000, 0.6))
            for _ in range(rng.randint(3, 9)):
                move(t + rng.uniform(1, 16) * HOUR, mules[0], None, rupees(7_000, 0.5))
        a.mules.update(mules)

    # Known patterns: spread over all 60 days.
    for pattern in TRAIN_PATTERNS:
        for day in range(1, DAYS - 1):
            if rng.random() < 0.65:
                attack(pattern, day)
    # Held-out patterns: only in the test days.
    for pattern in HELD_OUT:
        for day in range(VAL_END, DAYS - 1):
            if rng.random() < 0.9:
                attack(pattern, day)

    # Put everything in the order of time and give the final numbers.
    raw.sort(key=lambda r: r[0])
    payments = []
    for i, (ts, kind, src, dst, amount, attack_id) in enumerate(raw):
        payments.append(Payment(i, ts, kind, src, dst, amount))
        if attack_id is not None:
            attacks[attack_id].payments.add(i)
    return World(accounts, payments, attacks)


def day_of(ts: float) -> int:
    return int((ts - START) // DAY)
