# Hawk X3: Implementation Plan

**Read first:** [ARCHITECTURE.md](ARCHITECTURE.md) and [BUILD_RULES.md](BUILD_RULES.md).

**How this plan works:** one phase at a time. A phase is finished only when its check passes, not on a date. You set the pace.

**Every phase ends with:** your own explanation of the goal, simple comments on nearly every code line, tests, one short decision note, one failure you reproduced, and a 60-second explain-back.

| Milestone | Phases | What you can show if you stop here |
|---|---|---|
| **A. Correct bank** | 0-3 | A concurrent, crash-safe double-entry ledger |
| **B. Provable bank** | 4-6 | CDC, reconciliation and Break the Bank |
| **C. Data platform** | 7-8 | Spark + Iceberg lakehouse included in the proof |
| **D. Risk engine** | 9-12 | Mule detection, live scoring and Control Room |
| **E. Finished project** | 13-14 | AWS run, public demo and interview pack |

---

## Phase 0: Kill-shot. Can this stack run and survive a crash?

**You learn:** Docker profiles, Kafka, CDC, Debezium, replication slots.

**Build:** `versions.env` with exact compatible versions. Smallest stack: Postgres → Debezium → Kafka → small Python consumer.

**Test:** insert 10,000 rows, kill the consumer halfway, restart it, compare totals. Run a small Spark + Iceberg job separately. Record real memory use for every service.

**✅ Done when:** RAM is measured, the place to run it is chosen, no rows were lost, and a Spark job wrote one Iceberg table.

---

## Phase 1: Money core and database guards

**You learn:** Java basics, double-entry accounting, debit vs credit, constraints, triggers.

**Build:** Spring Boot project with Maven Wrapper. Flyway migrations. Pure Java `Money`, `PaymentState` and `JournalRecipe`. Database guards for H1, H2, H3, H6 and H7.

**Tests first:** an unbalanced journal cannot commit, entries cannot be edited or deleted, money cannot be zero or negative.

**✅ Done when:** direct SQL cannot break any of these rules.

---

## Phase 2: Safe on-us payments

**You learn:** transactions, row locks, isolation, idempotency, deadlocks, property tests.

**Build:** account API, statement API and on-us payments with ordered locks.

**Tests:** same payment fired 100 times, opposite transfers in parallel, random transfer sequences with jqwik.

**✅ Done when:** the payment posts once, no deadlocks occur, and debits equal credits after 100,000 payments.

---

## Phase 3: UPI switch, outward, inward and recovery

**You learn:** clearing accounts, timeouts, unknown states, voids, reversals, crash recovery.

**Build:** UPI Switch Simulator with hidden truth and fault injection. Outward and inward flows, reversals, refunds and the recovery worker.

**Tests:** inject a crash at every point in the crash map (ARCHITECTURE section 5.8).

**✅ Done when:** every crash recovers, and the customer's money matches the switch's truth.

---

## Phase 4: Reliable event publishing

**You learn:** dual-write problem, outbox, Debezium Outbox Event Router, partitions, ordering, at-least-once.

**Build:** outbox writes in every money transaction, connector config, topics, event schemas, per-account sequence checks and a verifying consumer.

**Tests:** kill Debezium and Kafka during traffic, then compare Postgres and Kafka.

**✅ Done when:** every committed event arrives, no event exists without a commit, and sequence gaps are detected when deliberately created.

---

## Phase 5: Settlement and reconciliation

**You learn:** settlement, netting, control totals, three-way matching, breaks, precision and recall.

**Build:** settlement file generator, secure file import, reconciliation classifier, break ageing, settlement journal and adjustment flow.

**Tests:** every break type in the decision table, the same file imported twice, a corrupt file.

**✅ Done when:** injected faults are found, and measured precision and recall are reported per break type.

---

## Phase 6: `hawk prove` and Break the Bank

**You learn:** chaos engineering, independent verification, invariants.

**Build:** `hawk prove` with all checks that apply so far. A chaos runner with one command for the full scenario list.

**Tests:** deliberately corrupt a test database and confirm `hawk prove` **fails**. A checker that cannot fail proves nothing.

**✅ Done when:** one command runs all chaos scenarios and exits with an error if any paisa disagrees.

---

## Phase 7: Bronze lakehouse

**You learn:** Spark, micro-batches, checkpoints, Iceberg snapshots, catalogs.

**Build:** Spark Structured Streaming from Kafka to Iceberg bronze using catch-up runs. DLQ for bad records.

**Tests:** kill Spark mid-batch and restart.

**✅ Done when:** every Kafka event is in bronze after recovery.

---

## Phase 8: Silver, gold and data quality

**You learn:** `MERGE`, deduplication, late events, data modelling, time travel.

**Build:** silver and gold tables, quality checks, snapshot IDs in proof reports. Add H12 to `hawk prove`.

**Tests:** replay the same batch, add late events, change a schema field.

**✅ Done when:** gold totals exactly match the ledger after a mid-stream restart.

---

## Phase 9: Mule simulator and rules baseline

**You learn:** money mules, class imbalance, delayed labels, why a baseline matters.

**Build:** six attack patterns, a hidden truth file, delayed labels. Explainable rules. Lock the held-out patterns and test period **before** modelling.

**✅ Done when:** rule performance is measured on a time-based split.

---

## Phase 10: Features and LightGBM

**You learn:** point-in-time features, leakage, LightGBM, recall at a fixed false-alarm rate, SHAP, MLflow.

**Build:** pure feature functions, training data from gold, time-based training, top-3 reasons.

**Tests:** a leakage test that fails if any feature uses a future event.

**✅ Done when:** a table compares rules vs model on later data. An honest "no gain" is acceptable.

---

## Phase 11: Graph mule detection

**You learn:** graphs, fan-in and fan-out, cycles, connected components, ablation tests, and graph neural networks (GNNs).

**Build:** graph snapshots with `available_at`, NetworkX features, and model comparison with and without them. Then a small GNN challenger, such as GraphSAGE in PyTorch Geometric, trained on the same snapshots. Train it offline on Colab if RAM is short. ([Decision 0003](decisions/0003-gnn-mule-detection-shadowgraph.md))

**✅ Done when:** a table reports rules vs LightGBM without graph features vs LightGBM with graph features vs GNN, including held-out mule patterns. The GNN is kept only if it beats the baseline.

---

## Phase 12: Live scoring and Control Room

**You learn:** consumer groups, training-serving skew, Server-Sent Events, observability.

**Build:** Risk Worker, alerts, reversible debit block, Control API, React Control Room and Grafana. GNN rescoring in small batches, if Phase 11 kept it. A **money-trail map**: click a flagged account to see the chain of payments around it. ([Decision 0003](decisions/0003-gnn-mule-detection-shadowgraph.md))

**Tests:** kill the Risk Worker during an attack, confirm payments continue and scoring catches up.

**✅ Done when:** one live run shows money flow, chaos, a caught mule ring and the final proof.

---

## Phase 13: Short AWS run

**You learn:** Terraform, IAM, OIDC, S3, Glue, Athena, KMS, cost control.

**Before anything:** re-check Free plan credits and end date. If it has ended, agree a paid budget with you first.

**Build:** Terraform for the AWS setup in ARCHITECTURE section 19, with auto-termination and budget alerts.

**✅ Done when:** one command creates it, a full proof passes in AWS, one command removes it, and cost per run is recorded.

---

## Phase 14: Public demo and interview pack

**Build:** recorded run for a free public Control Room, README with diagram and measured results, load-test report, 2-minute video, known limitations.

**Be ready to answer:**

- Why double-entry, and what guarantees debits equal credits?
- Why is a customer's deposit a liability?
- What is the hot account problem?
- How does a deadlock happen, and how did you stop it?
- Why outbox plus Debezium instead of writing to Kafka?
- At-least-once vs exactly-once?
- What if Debezium is down for a day?
- How does Spark avoid double-counting after a retry?
- What does three-way reconciliation catch?
- How did you prevent leakage in graph features?
- What changes at real bank scale?

**✅ Done when:** a public link works on your phone, and you can explain each phase in 60 seconds without notes.
