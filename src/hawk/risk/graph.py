"""graph.py - looks at WHO pays WHOM, not at one account alone (Phase 11).

What this file does: once an hour it takes a snapshot of the last 3 days of customer-to-customer payments
  and gives each account seven graph numbers: how many people around it, is it inside a money loop, and so on.
Who uses it: compare.py (training), gnn.py (same snapshots, other method) and worker.py (live).
CAREFUL (leakage): a real snapshot takes time to compute. The one taken at 10:00 may be used only from
  available_at = 10:05. walk() is the one place that decides this; tests/risk/test_risk.py checks it.
Shops are left out: half the bank pays the same shops, so everybody would look connected to everybody.
Safe to change: EVERY, WINDOW and BIG (CHANGE ME), then run `hawk risk compare`.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator, Sequence

# networkx knows the usual questions about networks: loops, groups, neighbours.
import networkx as nx
import numpy as np

from hawk.risk.dataset import Table
from hawk.risk.simulate import DAY, HOUR, MIN, START, Payment, World

EVERY = HOUR  # CHANGE ME: a new snapshot this often.
DELAY = 5 * MIN  # CHANGE ME: time to compute it. available_at = taken at + DELAY.
WINDOW = 3 * DAY  # CHANGE ME: how far back a snapshot looks.
BIG = 500_000  # CHANGE ME: paise (5,000 rupees). Only links this big count for loops and groups; friends' small change does not.
NAMES = ["g_fan_in", "g_fan_out", "g_two_hop", "g_ring", "g_component", "g_pass", "g_neighbour_pass"]


def snapshot(window: Sequence[Payment], customers: set[str]) -> dict[str, tuple[float, ...]]:
    """{account: its numbers, in NAMES order} from these payments only."""
    # (payer, receiver) -> total money. defaultdict(int) starts every sum at 0.
    links: dict[tuple[str, str], int] = defaultdict(int)
    came, went = defaultdict(int), defaultdict(int)
    for p in window:
        if p.dst in customers:
            came[p.dst] += p.amount
        if p.src in customers:
            went[p.src] += p.amount
            if p.dst in customers:
                links[p.src, p.dst] += p.amount
    # All links, and a second network with the big ones only.
    g = nx.DiGraph(links.keys())
    big = nx.DiGraph(link for link, paise in links.items() if paise >= BIG)
    # Strongly connected = you can follow the money out of an account and back to it: a loop.
    ring = {a: len(c) for c in nx.strongly_connected_components(big) for a in c}
    # Weakly connected = linked in any direction.
    group = {a: len(c) for c in nx.weakly_connected_components(big) for a in c}
    # 1 = everything that came in went out again. Only for accounts where real money came in.
    passed = {a: min(1.0, went[a] / paise) for a, paise in came.items() if paise >= BIG}
    out = {}
    for a in came.keys() | went.keys():
        # Whom it paid, and who paid it.
        after, before = (set(g.succ[a]), set(g.pred[a])) if a in g else (set(), set())
        # Accounts that are two steps away, without the direct ones and itself.
        two = set().union(*(g.succ[b] for b in after)) - after - {a}
        # The seven numbers, in the order of NAMES.
        out[a] = (len(before), len(after), len(after) + len(two), ring.get(a, 1), group.get(a, 1), passed.get(a, 0.0),
                  max((passed.get(b, 0.0) for b in after | before), default=0.0))
    return out


def walk(world: World, t: Table) -> Iterator[tuple[slice, list[Payment]]]:
    """For each hour: (the table rows that may use this snapshot, the payments the snapshot was made from)."""
    # The times of all payments, sorted.
    paid_at = [p.ts for p in world.payments]
    taken = START
    while taken + DELAY <= t.ts[-1]:
        # Which table rows may use this snapshot: only those AFTER it was ready.
        rows = slice(*np.searchsorted(t.ts, [taken + DELAY, taken + EVERY + DELAY]).tolist())
        if rows.start < rows.stop:
            yield rows, world.payments[bisect_left(paid_at, taken - WINDOW):bisect_left(paid_at, taken)]
        taken += EVERY


def graph_features(world: World, t: Table) -> np.ndarray:
    """One row of NAMES per table row. An account the snapshot has not seen gets the "alone" values."""
    customers = {a.id for a in world.accounts.values() if a.kind == "CUSTOMER"}
    # Values for an account nobody has dealt with.
    alone = (0, 0, 0, 1, 1, 0.0, 0.0)
    # Start with "alone" everywhere, then fill in what we know.
    X = np.tile(np.array(alone, dtype=np.float32), (len(t.ts), 1))
    for rows, window in walk(world, t):
        seen = snapshot(window, customers)
        X[rows] = [seen.get(a, alone) for a in t.account[rows].tolist()]
    return X
