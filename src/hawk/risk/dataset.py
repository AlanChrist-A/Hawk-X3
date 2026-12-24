"""dataset.py - replays the simulated bank and builds one table row per (payment, customer touched) (Phases 9-11).

What this file does: walks the payments in time order. After each one it asks features.py how each
  customer on either side looks NOW, exactly as the live worker does. Also adds the labels.
Two kinds of label, never mixed up:
  truth      who really was a mule. Only evaluate.py uses it, to score the results.
  reported   what the bank KNOWS at a given time. A victim complains days later, and one attack in ten is
             never reported. Training may use only reports that had arrived by the training date.
Who uses it: hawk risk rules / train / compare.
Safe to change: REPORT_DELAY and NEVER_REPORTED (CHANGE ME), then retrain.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, fields
from pathlib import Path

import numpy as np

from hawk.risk.features import History, features
from hawk.risk.simulate import DAY, HELD_OUT, START, TRAIN_END, VAL_END, World, simulate

# Where big, rebuildable files go (not in git).
CACHE = Path("data/risk")
LOCK = Path(__file__).with_name("lock.json")  # Written once, before any model existed.
REPORT_DELAY = 4 * DAY  # CHANGE ME: average time until a victim's complaint reaches the bank.
NEVER_REPORTED = 0.10  # CHANGE ME: share of attacks nobody ever reports.


# A dataclass writes __init__ for us. All arrays have the same length: one entry per row.
@dataclass
class Table:
    names: list[str]  # Feature names, one per column of X.
    X: np.ndarray
    payment: np.ndarray  # Which payment caused this row.
    account: np.ndarray  # Which customer it is about.
    ts: np.ndarray
    truth: np.ndarray  # 1 = this account was a mule in this payment's attack.
    attack: np.ndarray  # Attack id, or -1.
    reported_at: np.ndarray  # When the bank learns of it; infinity = never.

    @property
    def day(self) -> np.ndarray:
        # Which day (0 to 59) each row belongs to.
        return ((self.ts - START) // DAY).astype(int)

    def known(self, at: float) -> np.ndarray:
        """The labels the bank has at time `at`."""
        # 1 if the complaint has arrived by then, otherwise 0.
        return (self.reported_at <= at).astype(int)


def locked_world() -> World:
    """The one agreed bank. CAREFUL: refuses to run if the simulator no longer makes the locked data."""
    # Make the data again from the seed and compare the fingerprint.
    lock = json.loads(LOCK.read_text())
    world = simulate(lock["seed"])
    if world.fingerprint() != lock["fingerprint"]:
        raise RuntimeError("the simulated data changed since it was locked; every earlier result is now void")
    return world


def write_lock(seed: int = 7) -> None:
    """Fixes the data, the split and the held-out patterns BEFORE any modelling."""
    if LOCK.exists():
        raise RuntimeError(f"{LOCK} already exists; the test period must not be chosen twice")
    world = simulate(seed)
    # Write down everything that must not change later.
    LOCK.write_text(json.dumps({
        "lock": 2, "why": "lock 1 was too easy: honest customers almost never received large sums (Decision 0011, section 3)",
        "seed": seed, "train_days": [0, TRAIN_END - 1], "validation_days": [TRAIN_END, VAL_END - 1],
        "test_days": [VAL_END, 59], "held_out_patterns": list(HELD_OUT), "payments": len(world.payments),
        "attacks": len(world.attacks), "fingerprint": world.fingerprint()}, indent=2) + "\n")


def table(world: World) -> Table:
    """build(), remembered on disk. The key covers the data AND the code, so a stale table is never used."""
    # The code itself is part of the key: change it, and the table is built again.
    code = b"".join(Path(__file__).with_name(f).read_bytes() for f in ("simulate.py", "features.py", "dataset.py"))
    path = CACHE / f"table-{hashlib.sha256(world.fingerprint().encode() + code).hexdigest()[:16]}.npz"
    # Built before with the same code? Load it.
    if path.exists():
        saved = np.load(path)
        return Table(saved["names"].tolist(), *(saved[f.name] for f in fields(Table)[1:]))
    # Otherwise build it (slow) and save it.
    t = build(world)
    CACHE.mkdir(parents=True, exist_ok=True)
    for old in CACHE.glob("table-*.npz"):
        old.unlink()  # Made by older code.
    np.savez(path, **{f.name: getattr(t, f.name) for f in fields(Table)})
    return t


def build(world: World) -> Table:
    rng = random.Random(99)  # Its own seed, so the labels do not disturb the simulator's random numbers.
    # payment id -> the attack it belongs to.
    owner = {p: a for a in world.attacks for p in a.payments}
    # About one attack in ten is never reported.
    silent = {a.id for a in world.attacks if rng.random() < NEVER_REPORTED}
    # One History per account.
    books: dict[str, History] = {}
    X, meta = [], []
    for p in world.payments:
        attack = owner.get(p.id)
        # When does the bank hear about it? A random delay, or never.
        complaint = p.ts + rng.expovariate(1 / REPORT_DELAY) if attack and attack.id not in silent else float("inf")
        # A payment touches up to two of our customers: the payer and the receiver.
        for me in (p.src, p.dst):
            if me is None or world.accounts[me].kind != "CUSTOMER":
                continue  # Shops are paid by many strangers all day; they are not scored.
            # setdefault = get it, or make a new one the first time.
            book = books.setdefault(me, History(START))
            book.add(p, me)
            # How does this customer look right after this payment?
            f = features(book, world.accounts[me], p.ts)
            # Was this customer really a mule in this attack? (the hidden truth)
            mule = attack is not None and me in attack.mules
            # One row of numbers, and one row of facts about it.
            X.append(tuple(f.values()))
            meta.append((p.id, me, p.ts, mule, attack.id if mule else -1, complaint if mule else float("inf")))
    # zip(*meta) turns rows into columns.
    payment, account, ts, truth, attack_ids, reported = zip(*meta)
    return Table(list(f), np.array(X, dtype=np.float32), np.array(payment), np.array(account), np.array(ts),
                 np.array(truth, dtype=int), np.array(attack_ids), np.array(reported))


def split(t: Table) -> dict[str, np.ndarray]:
    """Row masks, by TIME. The past trains, the future tests."""
    return {"train": t.day < TRAIN_END, "validation": (t.day >= TRAIN_END) & (t.day < VAL_END), "test": t.day >= VAL_END}
