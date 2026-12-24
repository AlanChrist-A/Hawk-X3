# Hawk X3: Current Status

**New here? Start with [LEARN.md](LEARN.md).**

**Status on Dec 23, 2026:** Phases 0-12 are done. Phase 14's demo is public. Phase 13's AWS run passed on the second try. Tests: 112 Java, 207 Python and 5 page tests, all passing on Dec 24. After the load test, the lake was caught up and `hawk prove` passed 22 of 22 (18,458 payments).

| Phase | Result | Details |
|---|---|---|
| 0: Stack and crash test | Passed. 0 rows lost; Spark + Iceberg works; about 1.2 GB RAM | [PHASE0_RESULTS.md](PHASE0_RESULTS.md) |
| 1: Money core and database guards | Passed. 30/30 tests; direct SQL cannot break H1, H2, H3, H6 or H7 | [PHASE1_RESULTS.md](PHASE1_RESULTS.md) |
| 2: Safe on-us payments | Passed. 55/55 tests; 100 identical requests post once; 0 deadlocks; 100,000 payments with balanced books (263/s) | [PHASE2_RESULTS.md](PHASE2_RESULTS.md) |
| 3: UPI switch, outward, inward, recovery | Passed. 91/91 Java + 8 switch tests; all 11 crash points recover; real kill during 330 payments: all agree with the switch's truth (**corrected Dec 10:** the first kill was fake; the re-run with a real kill passed) | [PHASE3_RESULTS.md](PHASE3_RESULTS.md) |
| 4: Reliable event publishing | Passed. 98/98 Java + 3 verifier tests. Killed Debezium, Kafka and the consumer during 2,120 payments: all 10,080 outbox events reached Kafka, 0 lost, 0 invented; a deliberate gap was detected | [PHASE4_RESULTS.md](PHASE4_RESULTS.md) |
| 5: Settlement and reconciliation | Passed. 106/106 Java + 49 Python tests. 32 injected faults across 8 break types: precision and recall 1.00 for every type, 0 false alarms; bad files refused; H11 clearing balances explained to the paisa | [PHASE5_RESULTS.md](PHASE5_RESULTS.md) |
| 6: `hawk prove` and Break the Bank | Passed. 109/109 Java + 38 prove tests. 9 chaos scenarios from a fresh wipe in 8.5 min; prove passed all 18 checks after every one; 5 kinds of DB corruption each caught by the right check | [PHASE6_RESULTS.md](PHASE6_RESULTS.md) |
| 7: Bronze lakehouse (Spark + Iceberg) | Passed. 41/41 cases where the Spark and judge validators agree; Spark killed at 3 points inside a batch, and each restart wrote nothing twice; 36 poison kinds all in the DLQ; real tampering caught by P19/P20; full Break the Bank (11 scenarios) PROVED 20/20 after every one, in 29.2 min |  [PHASE7_RESULTS.md](PHASE7_RESULTS.md) |
| 8: Silver, gold, quality, schema evolution | **Passed** on Dec 23: 12/12 chaos scenarios from a wipe in 54.9 min, prove 22/22 after every one | [PHASE8_RESULTS.md](PHASE8_RESULTS.md) |
| 9-11: Mule simulator, rules, LightGBM, graph, GNN | Done. On later days LightGBM caught 89% of mule account-days at 0.5% false alarms, rules 21% at 1%. The GNN lost and was dropped | [PHASE9_TO_11_RESULTS.md](PHASE9_TO_11_RESULTS.md) |
| 12: Live scoring and Control Room | Done. Live drill passed twice from a wipe: 3 of 3 mules blocked, 22/22 | [PHASE12_RESULTS.md](PHASE12_RESULTS.md) |
| 13: Short AWS run | **Passed** on Dec 23, second try: 12/12 scenarios in 22.8 min, prove 22/22, drill passed. About $0.05 of credit (estimate). Everything on AWS was removed the same day | [infra/aws/README.md](../infra/aws/README.md) |
| 14: Public demo and interview pack | README, demo build, interview notes and load test done. The latency target is met only in some runs. Live: https://hawk-x3.alanchrist.workers.dev | [LOADTEST.md](LOADTEST.md), [INTERVIEW.md](INTERVIEW.md) |

Decisions: [0001](decisions/0001-phase0-stack-and-commit-order.md), [0002](decisions/0002-money-rules-live-in-the-database.md), [0003](decisions/0003-gnn-mule-detection-shadowgraph.md), [0004](decisions/0004-idempotency-locking-and-app-role.md), [0005](decisions/0005-switch-recovery-and-crash-testing.md), [0006](decisions/0006-outbox-triggers-and-verifier.md), [0007](decisions/0007-settlement-and-reconciliation.md), [0008](decisions/0008-hawk-prove-and-break-the-bank.md), [0009](decisions/0009-bronze-lakehouse.md), [0010](decisions/0010-silver-gold-and-schema-evolution.md), [0011](decisions/0011-mule-simulation-and-fair-evaluation.md), [0012](decisions/0012-live-scoring-and-control-room.md).

## Open

- **Your part, for every phase:** a summary in your own words, a 60-second explain-back, and one small rewrite without AI.
- **On GitHub since Dec 24, 2026:** https://github.com/AlanChrist-A/Hawk-X3. Before that, the project had no git history, so the first commit holds all phases at once.
- **Study comments (Dec 24):** simple comments added to nearly every step of the Java, Python, page, test and setup files, and the guide [LEARN.md](LEARN.md). Only comments and line breaks changed: the code without comments was compared with the version before. The migrations `V1` to `V9` were left alone on purpose, because Flyway refuses to start if one of them changes.
- **Second version of the page (Dec 24):** a scroll story that explains the project without technical words, a large boarding pass, one-click disasters, stamps, money words, new fonts and a runway header. Published on Dec 24 at https://hawk-x3.alanchrist.workers.dev; see [DESIGN.md](../DESIGN.md).
- **New page (Dec 23, night):** the Control Room is now an airport, built from the user's choice. See [DESIGN.md](../DESIGN.md). New: build your own simulation, follow one payment, a bank model in the browser for the public version.
  - Tried on the real bank: your own payment, ledger crash, lost messages, wrong settlement file, fraud ring and 60 copies of a payment. Mule 1 was stopped 3 seconds after the payment.
  - New in `hawk live`: a simulated reviewer clears honest customers after 20 seconds. Before it, the model had stopped 32 of 40 honest customers in half an hour, because the demo squeezes days of shopping into minutes. The drill does not use it, so the published drill results are unchanged.
  - Tests run after the change: `tests/live` and `tests/test_core_is_pure.py` (16 passed), page tests (5 passed). The full Python and Java suites were not repeated.
  - Published to https://hawk-x3.alanchrist.workers.dev on Dec 24, 2026. To publish a later change: `cd web; npm run build:demo; npx wrangler deploy`.
- **Plan check (Dec 23, evening):** the design was compared with the code. Added: break ages in the Control Room, `tests/test_core_is_pure.py`, and `.github/workflows/ci.yml`. The CI file runs on every push to GitHub.
- **In the design but not built:** ECR, OIDC, Glue, Athena, CloudWatch and an own KMS key on AWS; one chaos button per scenario; Spark snapshots on the page. ARCHITECTURE sections 13 and 19 say so. The add-ons in section 18 were never part of version 1.
- **Security (Dec 22, 2026):** every service now listens on 127.0.0.1 only: compose ports, and the ledger via `server.address`. Before this, the switch and the ledger API (no login, can create money) were reachable from Public Wi-Fi through the Windows firewall's Docker/Java rules. `hawk recon fetch` also refuses settlement file names that could write outside its inbox. The practice passwords are safe only because of the 127.0.0.1 binding: Phase 13 (AWS) must use real secrets and a login.
- **Dependency scan (Dec 23, 2026):** 85 Python and 45 Java packages checked against osv.dev, web packages with `npm audit` (0 found). Two hits:
  - Tomcat 11.0.27, CVE-2026-118028 (critical). Hawk does not use the affected RewriteValve. Upgraded to 11.0.29 anyway (`tomcat.version` in `ledger/pom.xml`).
  - LightGBM 4.7.0, CVE-2026-92786 (high), no fix released yet. It needs a crafted model file. **Never load a model file you did not train yourself.**
- **Docker image scan (Dec 23, 2026, evening):**
  - Switch image: Python 3.12.10 had 33 Debian security updates waiting. Moved to 3.12.16.
  - Postgres 16.16: pulled the re-published image, because the old copy had 11 updates waiting.
  - After both changes: Java tests and `hawk prove` passed. The 197 Python tests ran just before them. The full Break the Bank run was then repeated on the new images: **12 of 12 passed, prove 22/22 after every one, 52.1 minutes**. It was the second attempt: the first broke at 17:40 when Docker's Linux machine (WSL) stopped suddenly, after 2 scenarios had passed. The cause was not found; free memory had been down to 0.1 GB shortly before.
  - Java libraries inside the Kafka, Debezium and Spark images: 666 checked against osv.dev. The Kafka image had no critical or high hits. Debezium and Spark had 80 critical or high hits, nearly all in Netty, Jackson, Guava, Jetty and JLine. The one critical bug (CVE-2026-75595, Netty) needs TLS with several host names, which Hawk does not use.
  - **These hits are still there.** Kafka 4.3.2, Debezium 3.6.4 and Spark 4.1.4 were already the newest releases of their lines, so there is nothing newer to move to yet. What limits the risk: every port listens on 127.0.0.1 only. Recheck when a new release comes out.
  - Spark's Kafka reader also brings lz4-java 1.8.0 (CVE-2025-12183 and CVE-2025-66566, both high). It matters only if someone can put crafted messages into Kafka.
  - Not covered: 208 jars that do not say who made them, Fedora packages in the Debezium image, and the Prometheus and Grafana images. About 86 Ubuntu updates are waiting in the Spark image and 22 Alpine ones in the Kafka image.
- Keep the laptop awake during `hawk chaos`: a sleep made run 1 fail on a wall-clock deadline (PHASE7_RESULTS.md).
- Kafka Connect touched its 700 MB cap without being killed. Watch it.
- Limits: PHASE2_RESULTS.md section 5, PHASE3_RESULTS.md section 4, and PHASE6_RESULTS.md (for example, run 6 caught 0 payment-level reorders, only entry-level ones).

## How to run

```powershell
# Ledger tests (Docker Desktop must be running; Testcontainers starts its own Postgres)
cd ledger
.\mvnw.cmd clean test
# Full 100,000-payment check (about 7 minutes)
.\mvnw.cmd test "-Dtest=PaymentLoadTest" "-Dhawk.load.payments=100000"
# Run the API on http://localhost:8080 (compose Postgres must be up)
.\mvnw.cmd spring-boot:run
cd ..
# Phase 3: switch tests and the real-kill test
docker compose --env-file versions.env --profile core up -d --build postgres switch
uv run pytest tests/switch -q
cd ledger; .\mvnw.cmd -q -DskipTests package; cd ..
uv run python -m hawk.phase3.kill_test
# Phase 4: verifier tests and the Debezium/Kafka kill test
uv run pytest tests/phase4 -q
docker compose --env-file versions.env --profile core up -d postgres kafka connect
uv run python -m hawk.phase4.kill_test
# Phase 5: recon tests and the real-stack measurement (needs a switch DB with no settlement cycles yet)
uv run pytest tests/recon -q
docker compose --env-file versions.env --profile core up -d --build postgres switch
uv run python -m hawk.phase5.recon_test
# Phase 5 by hand: fetch, import, run, list breaks, write one off
uv run python -m hawk.recon fetch
uv run python -m hawk.recon import
uv run python -m hawk.recon run
uv run python -m hawk.recon breaks
# Phase 6: judge tests, prove the whole bank, then Break the Bank
# (chaos WIPES the compose volumes and the lake first, then rebuilds; about 100 minutes or more since Phase 8)
uv run pytest tests/prove -q
uv run hawk prove
uv run hawk chaos
# Phase 7: the bronze lakehouse (each Spark run takes about 60 s even with nothing new)
uv run pytest tests/lake -q
uv run hawk lake selftest          # Spark's validator vs the shared poison cases
uv run hawk lake bronze            # one catch-up run: Kafka -> hawk.bronze.events (+ hawk.bronze.dlq)
uv run hawk lake show              # what bronze holds, read without Spark
uv run hawk prove --catch-up-lake   # (--catch-up-bronze still works: same thing)
# Phase 8: silver, gold, quality checks, schema evolution, time travel
uv run pytest tests/lake tests/prove -q
uv run hawk lake selftest          # + the silver/gold self-test: replay, late, out of order, new column
uv run hawk lake run               # Kafka -> bronze -> silver -> gold -> 13 quality checks (exit 1 if one fails)
uv run hawk lake show              # every lake table, read without Spark
uv run hawk prove --catch-up-lake  # 22 checks; P21 silver = ledger, P22 (H12) gold = ledger
uv run hawk lake timetravel data\prove\prove-<time>.json   # re-read the exact snapshots an old proof saw
uv run hawk chaos --only kill_spark_mid_batch add_schema_field   # wipes first; schema needs a fresh V7 start
# Phases 9-12: train once, then run the live bank
uv sync --group risk
uv run hawk risk compare           # about 8 minutes; writes data\risk\model.txt
cd web; npm ci; npm run build; cd ..
uv run hawk live                   # http://127.0.0.1:8070
uv run hawk live --drill           # WIPES first; the scripted run, saved in data\live
docker compose --env-file versions.env --profile observe up -d   # optional Grafana: http://127.0.0.1:3300
# Phase 14: rebuild the public demo from the last drill
uv run python web/make_recording.py
cd web; npm run build:demo; cd ..  # the site is web\dist-demo
# Phase 0 stack + tests
docker compose --env-file versions.env --profile core up -d
uv run python -m hawk.phase0.crash_test
docker compose --env-file versions.env --profile lake run --rm spark-iceberg-smoke
docker compose --env-file versions.env --profile core --profile lake down
```

## Next

Only you can do these:

1. **Look at the real AWS cost** under Billing on Dec 24. At cleanup time AWS still showed $0 spent.
2. **Your part:** the explain-backs, with [INTERVIEW.md](INTERVIEW.md).
