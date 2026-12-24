# 0011: Simulated mules and a fair fight between detectors

**Date:** Dec 22, 2026. **Status:** accepted. **Phases:** 9, 10, 11.

## Context

We want to know whether a model finds money mules better than simple rules. It is easy to fool ourselves here: we write the attacks, the data and the detectors. So most of this decision is about not cheating.

## Decisions

### 1. History comes from a simulator, not from the ledger

The plan said training data comes from gold. It does not. **Why:** the ledger stamps every payment with the real clock, on purpose. It cannot hold 60 days of history that were made in one minute, and we will not add a way to fake its dates.

`simulate.py` makes payments with exactly the fields the real event `payment.state.changed` carries. The live worker (Phase 12) feeds real events from Kafka into the same feature code.

### 2. Honest customers also do mule-like things

Bill splitting (many people pay one), home sellers (many payers, swept out daily), salary in and rent out within minutes, savings circles (real money loops), customers who come back after a month away. Without them, one rule would catch everything and the numbers would mean nothing.

### 3. Locked before any model existed

`lock.json` was written first. It holds the seed, a fingerprint of all data, the split and the held-out patterns. A test fails if any of them changes, and `hawk risk` refuses to run.

**The lock was changed once, on Dec 22, 2026, and here is why.** With lock 1, LightGBM caught 95% of mule account-days, usually on the first stolen payment. That is not believable. Looking inside showed no leakage; the simulator was too easy. Honest customers almost never received a large sum except their salary, so "a large sum arrived" already meant "mule". Lock 2 gives honest customers big transfers, newly funded accounts, rent just under the limit and bills paid in parts. The attack code, the split, the held-out patterns, the rules' thresholds and the model's settings stayed the same (the random draws moved, so there are now 180 attacks instead of 167). The change was meant to make the job harder, and it did: LightGBM recall fell from 0.945 to 0.894. CAREFUL: I had already seen test results from lock 1 when I made lock 2, so this is weaker than a test set nobody has ever looked at. After lock 2 nothing was changed again, whatever the result.

| Days | Use |
|---|---|
| 0-34 | Training |
| 35-44 | Validation: when to stop training, and the alarm level |
| 45-59 | Test. Two attack patterns (circular flow, dormant activation) appear only here |

### 4. The bank learns the truth late

A victim complains about 4 days later on average, and 10% of attacks are never reported. Training sees only complaints that had arrived by day 35. The rest is trained as "honest", because a real bank would not know either.

### 5. How leakage is prevented, and how we know

| Danger | Guard | Test |
|---|---|---|
| A feature reads a later payment | `features()` stops at `ts <= now` | History with and without the future must give identical numbers |
| A graph is used before it was ready | `walk()`: a 10:00 snapshot is usable from 10:05 | Newest payment in the snapshot + 5 min must be before the row |
| Training sees the test days | Masks by day | Change every test-day number and label: the trained model is byte-for-byte the same |
| Live code differs from training code | One `features.py`, one `snapshot()` | The live scorer's input equals the training numbers, even for late events |

### 6. How detectors are compared

- The unit is one account on one day, because an investigator opens an account, not a payment.
- Each detector gets the same budget: at most 1% false alarms, set on the validation days and then left alone.
- The rules give few different scores, so ties are broken by money moved. **Found on the first run:** without this, the rules could only pick 0.1% or more than 1% false alarms and looked worse than they are. This change helps the rules, not the model.

### 7. Small choices

- **SHAP** values come from LightGBM itself (`pred_contrib`), which computes them exactly. No extra library.
- **The GNN is plain PyTorch.** GraphSAGE's two steps are about 15 lines, so PyTorch Geometric is not needed.
- **MLflow** is used through `mlflow-skinny` with local files. `uvx mlflow ui` can open them.
- **The GNN stays only if** it beats LightGBM on recall both overall and on the held-out patterns. This rule was in the code before the first run.

## The honest limit

We invented the attacks. A good result proves the method: time split, delayed labels, no leakage. It says nothing about real fraud.
