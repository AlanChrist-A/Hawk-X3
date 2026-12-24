"""gnn.py - the challenger: a small graph neural network, GraphSAGE style (Phase 11, Decision 0003).

The idea: graph.py's seven numbers were invented by hand. A GNN learns by itself what to look for around an
  account. Each account "listens" to the average of the accounts that paid it and the average of those it paid.
  Doing that twice lets news travel two steps.
      step 1  every account in the snapshot: own numbers + its payers' average + its receivers' average
      step 2  the account being scored: its numbers NOW + the step-1 answer of the accounts around it
It is written with plain PyTorch: these two steps are about 15 lines, so PyTorch Geometric is not needed.
CAREFUL: it uses walk() from graph.py, so it can only see snapshots that were already available.
Verdict: compare.py keeps it only if it beats LightGBM (keep_gnn there).
"""

from __future__ import annotations

import copy

# torch = PyTorch, the library for neural networks.
import numpy as np
import torch
from torch import nn

from hawk.risk.dataset import Table, split
from hawk.risk.evaluate import pr_auc
from hawk.risk.graph import walk
from hawk.risk.simulate import DAY, START, TRAIN_END, VAL_END, World

EPOCHS, WIDTH = 6, 32  # CHANGE ME: passes over the training days, and how many numbers describe an account.


class Sage(nn.Module):
    def __init__(self, inputs: int) -> None:
        super().__init__()
        # Step 1: three groups of numbers in, 32 numbers out.
        self.first = nn.Linear(3 * inputs, WIDTH)
        # Step 2: ReLU lets the network learn bends, Dropout switches off 20% at random so it cannot learn by heart.
        self.second = nn.Sequential(nn.Linear(inputs + 2 * WIDTH, WIDTH), nn.ReLU(), nn.Dropout(0.2), nn.Linear(WIDTH, 1))

    @staticmethod
    def average(h: torch.Tensor, to: torch.Tensor, frm: torch.Tensor, n: int) -> torch.Tensor:
        """For each of n accounts: the mean of h over the accounts it listens to (zeros if none)."""
        # How many neighbours each account has. At least 1, so we never divide by zero.
        count = torch.zeros(n).index_add_(0, to, torch.ones(len(to))).clamp(min=1)
        # Add up the neighbours' numbers, then divide: the average.
        return torch.zeros(n, h.shape[1]).index_add_(0, to, h[frm]) / count[:, None]

    def forward(self, nodes, src, dst, now, me):
        """nodes = everyone's numbers at the snapshot; src -> dst = who paid whom; now/me = the rows to score and their node."""
        n = len(nodes)
        # Each account hears its payers and its receivers.
        h = torch.relu(self.first(torch.cat([nodes, self.average(nodes, dst, src, n), self.average(nodes, src, dst, n)], 1)))
        # The second round: the neighbours have already heard their own neighbours.
        around = torch.cat([self.average(h, dst, src, n), self.average(h, src, dst, n)], 1)
        # One number per row: the score.
        return self.second(torch.cat([now, around[me]], 1)).squeeze(1)


def batches(world: World, t: Table, X: torch.Tensor) -> list[tuple]:
    """One batch per hourly snapshot: (rows, node numbers, src, dst, node of each row)."""
    customers = {a.id for a in world.accounts.values() if a.kind == "CUSTOMER"}
    # (payment, account) -> row number in the table.
    row_of = {(p, a): i for i, (p, a) in enumerate(zip(t.payment.tolist(), t.account.tolist()))}
    out = []
    for rows, window in walk(world, t):
        latest: dict[str, int] = {}  # Each account's newest table row inside the window: how it looked at the snapshot.
        links = set()
        # Collect the newest state of every account and all links.
        for p in window:
            for a in (p.src, p.dst):
                if a in customers:
                    latest[a] = row_of[p.id, a]
            if p.src in customers and p.dst in customers:
                links.add((p.src, p.dst))
        # Give every account a number, because a network cannot work with names.
        node = {a: i for i, a in enumerate(latest)}
        accounts = t.account[rows].tolist()
        for a in accounts:
            node.setdefault(a, len(node))  # Not in the snapshot: scored on its own numbers, with nobody around it.
        # The numbers of all accounts; zeros for those we know nothing about.
        nodes = torch.zeros(len(node), X.shape[1])
        if latest:
            nodes[: len(latest)] = X[list(latest.values())]
        ends = torch.tensor([(node[a], node[b]) for a, b in sorted(links)], dtype=torch.long).reshape(-1, 2)
        out.append((rows, nodes, ends[:, 0], ends[:, 1], torch.tensor([node[a] for a in accounts])))
    return out


def gnn_score(world: World, t: Table, seed: int = 7) -> np.ndarray:
    """Trains on the training days, keeps the best epoch on the validation days, returns a score for every row."""
    # The same seed gives the same result.
    torch.manual_seed(seed)
    torch.set_num_threads(4)
    part = split(t)
    squeezed = np.sign(t.X) * np.log1p(np.abs(t.X))  # Rupee amounts span 6 orders of magnitude; logs tame them.
    mean, std = squeezed[part["train"]].mean(0), squeezed[part["train"]].std(0) + 1e-6  # CAREFUL: from training days only.
    X = torch.tensor((squeezed - mean) / std, dtype=torch.float32)
    # CAREFUL: only complaints that had arrived by then.
    known = torch.tensor(t.known(START + TRAIN_END * DAY), dtype=torch.float32)
    known_later = t.known(START + VAL_END * DAY)
    everything = batches(world, t, X)
    # Where the training and validation days end in the table.
    train_ends, val_ends = np.searchsorted(t.ts, [START + TRAIN_END * DAY, START + VAL_END * DAY])
    training = [b for b in everything if b[0].stop <= train_ends]
    # The network, and Adam, which changes its weights step by step.
    model = Sage(X.shape[1])
    learn = torch.optim.Adam(model.parameters(), lr=0.003, weight_decay=1e-5)
    frauds = known[:train_ends].sum()
    loss_of = nn.BCEWithLogitsLoss(pos_weight=((train_ends - frauds) / frauds).sqrt())  # Fraud is rare: make it count more.

    def score(some: list[tuple]) -> np.ndarray:
        model.eval()
        out = np.full(len(t.ts), -20.0)  # Rows before the first snapshot: "no idea" = very low.
        with torch.no_grad():
            for rows, nodes, src, dst, me in some:
                out[rows] = model(nodes, src, dst, X[rows], me).numpy()
        return out

    validation = [b for b in everything if train_ends <= b[0].start and b[0].stop <= val_ends]
    best, best_state = -1.0, None
    for _ in range(EPOCHS):
        # One pass over the training days, in random order.
        model.train()
        for i in torch.randperm(len(training)).tolist():
            rows, nodes, src, dst, me = training[i]
            # Forget the old directions, measure the mistake, find out which way to change, change a little.
            learn.zero_grad()
            loss_of(model(nodes, src, dst, X[rows], me), known[rows]).backward()
            learn.step()
        # How good is it on the validation days?
        now = pr_auc(score(validation)[part["validation"]], known_later[part["validation"]])
        # Keep a copy of the best version so far.
        if now > best:
            best, best_state = now, copy.deepcopy(model.state_dict())
    # Go back to the best one.
    model.load_state_dict(best_state)
    return score(everything)
