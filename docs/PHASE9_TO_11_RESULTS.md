# Phases 9-11 Results: mule simulator, rules, LightGBM, graph and GNN

**Date:** Dec 22, 2026. **Decision:** [0011](decisions/0011-mule-simulation-and-fair-evaluation.md). **Run it:** `uv run --group risk hawk risk compare` (about 8 minutes on a quiet laptop).

**Done when (plan):** rules measured on a time-based split; a table comparing rules, LightGBM, LightGBM + graph and GNN on later days, including patterns nobody trained on. **Met.**

## 1. The data

228,292 simulated payments over 60 days, 180 mule attacks, 6 patterns. Locked in `src/hawk/risk/lock.json` (lock 2). Training: days 0-34. Alarm level and early stopping: days 35-44. Test: days 45-59, with 70 attacks. Circular flow and dormant activation never appear before day 45.

## 2. The comparison (test days, one row = one account on one day)

| | Rules | LightGBM | LightGBM + graph | GNN |
|---|---:|---:|---:|---:|
| Recall (mule account-days caught) | 0.207 | 0.894 | **0.917** | 0.828 |
| False alarms (budget: 1%) | 0.010 | 0.005 | 0.005 | 0.005 |
| PR-AUC | 0.316 | **0.912** | 0.911 | 0.851 |
| Precision in the top 100 | 0.55 | **1.00** | 0.99 | 0.99 |
| Recall, patterns seen in training | 0.302 | 0.915 | **0.930** | 0.829 |
| Recall, held-out patterns | 0.081 | 0.866 | **0.899** | 0.826 |
| Attacks with at least one mule caught | 64% | **100%** | **100%** | 98.6% |
| Mule money a block would have stopped | 19% | **92%** | **92%** | 89% |

Recall by pattern:

| Pattern | Rules | LightGBM | + graph | GNN |
|---|---:|---:|---:|---:|
| fan_in | 0.542 | 0.958 | 0.917 | 0.833 |
| pass_through | 0.412 | 0.882 | 0.882 | 0.882 |
| smurfing | 0.214 | 0.940 | 0.952 | 0.893 |
| layering | 0.297 | 0.878 | 0.919 | 0.743 |
| circular (held out) | 0.089 | 0.837 | 0.894 | 0.789 |
| dormant (held out) | 0.038 | 1.000 | 0.923 | 1.000 |

## 3. What was decided

- **The GNN is dropped.** The rule was written before the first run: it must beat the best LightGBM on recall both overall and on held-out patterns. It lost both.
- **The live model is plain LightGBM**, not the one with graph features. That choice uses only the validation days. Graph features gained 2-3 points of recall on the test days, but choosing by test results would be cheating.

## 4. Do not read these numbers as "Hawk catches 90% of mules"

- **We wrote the attacks.** Real fraudsters adapt. These numbers prove the method, not real-world performance.
- **The first version was too easy.** Lock 1 gave LightGBM 0.945. That looked wrong, the cause was honest customers who never received large sums, and it was fixed once (Decision 0011, section 3). Test results from lock 1 had been seen by then.
- **Part of the strength is account age.** A freshly opened mule account was caught on 96% of its mule days. A real customer whose account was misused: 66%, and only 25% on the first scored day row of the attack.
- "Median time to detection: 0 hours" means the first suspicious payment, scored after it had posted. The first payment always gets through.
- One seed. No error bars. Differences of 1-2 points between LightGBM and LightGBM + graph may be noise.

## 5. Problems met and fixed

| Problem | Fix |
|---|---|
| The simulator gave different data on each run (set order) | Sorted; two different hash seeds now give the same fingerprint |
| "Quiet days" looked odd because records start on day 0 | `History(records_from)` |
| The rules looked worse than they are: thousands of tied scores | Ties broken by money moved |
| MLflow 3 refuses plain files by default | `MLFLOW_ALLOW_FILE_STORE=true`, set in the code |
