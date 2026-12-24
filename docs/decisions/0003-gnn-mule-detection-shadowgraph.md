# Decision 0003: Add a graph neural network and a money-trail map to mule detection (ShadowGraph merge)

**Date:** Dec 2, 2026. **Status:** accepted by the user. It changes the plan for Phases 11 and 12 only, and nothing has been built for it yet.

## Context

The user considered a separate project, "ShadowGraph": UPI-style transactions with planted fraud rings, a graph neural network (GNN) scoring them in real time through Kafka, and an interactive map that lights up the money trail. About 70% of that is already in Hawk X3: the UPI-style simulator with mule rings, Kafka, graph features plus LightGBM (Phase 11), live scoring and the Control Room (Phase 12). A separate project would rebuild the same parts and look like a duplicate on a resume.

## Decision

1. **No new project.** ShadowGraph's two new parts move into Hawk X3.
2. **Phase 11 adds a GNN challenger.**
   - The baseline stays LightGBM with hand-made graph features (NetworkX).
   - The GNN is a small model, for example GraphSAGE in PyTorch Geometric, trained on the same `available_at` graph snapshots.
   - The GNN is kept only if it beats the baseline on **held-out mule patterns** (ring shapes not seen in training). An honest "no gain" is acceptable.
3. **Phase 12 adds a money-trail map** to the Control Room. Click a flagged account to see the chain of payments around it, with the alert reasons.
4. **Scoring is near-real-time, not per payment.** The GNN rescoring runs in small batches every few seconds or minutes on the latest snapshot. Rules and LightGBM still score each payment.

## Why

- A GNN learns ring patterns directly from the network, instead of from features we designed. Comparing it with the hand-made features is a fair ablation test and a strong interview story.
- Keeping it inside Hawk X3 means GNN results sit next to a ledger that proves every paisa balances. That combination is rarer than a standalone GNN fraud demo.

## Limits and checks

- **RAM:** only about 1 GB is free with Docker running. Train the GNN on a big graph offline, on Colab or a GPU machine. Keep the live demo graph small. Measure memory before choosing the graph size.
- **Leakage:** the GNN must use only snapshots with `available_at` before the scoring time, just like the features.
- **Novelty:** GNN fraud projects on public datasets (Elliptic, IBM AML) are fairly common. The value here is the held-out test, the live scoring and the link to the proven ledger. Do not claim it is rare.

## Options not chosen

- **Standalone ShadowGraph project:** it duplicates the simulator, Kafka and mule detection.
- **Replace LightGBM with the GNN:** it loses the baseline, so we could not show whether the GNN helps.
- **Per-payment GNN scoring:** too slow and heavy on this laptop.
