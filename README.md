# Hawk X3

A simulated mini-bank that I crash on purpose, and that still proves where every paisa went.

**[Open the demo](https://hawk-x3.alanchrist.workers.dev)**: the bank drawn as an airport. Choose what goes wrong, run it, and check the books. It runs a small model of the bank in your browser; a recording of one real run on my laptop is one click away.

All money, customers, banks and payment-network data are simulated. Nothing here touches a real bank or real UPI.

## What it does

- **Moves money safely.** A Java ledger with double-entry rules enforced by Postgres itself. The same payment sent 100 times is made once.
- **Survives crashes.** The ledger, Kafka, Debezium, Spark and the risk worker can each be killed mid-payment.
- **Proves it.** `hawk prove` is a separate judge. It compares the ledger, the payment network, the settlement file, Kafka and the data lake, and runs 22 checks.
- **Finds money mules.** A LightGBM model scores live payments, explains itself in plain words and blocks the account. If it dies, payments carry on.

```mermaid
flowchart LR
  C[Customers] -->|payment + idempotency key| L[Ledger<br/>Java, Spring Boot]
  L <-->|outward, inward, status| S[UPI switch simulator<br/>knows the truth, injects faults]
  L -->|one transaction| P[(Postgres<br/>journals, balances, outbox)]
  P -->|write-ahead log| D[Debezium] --> K[[Kafka]]
  K --> R[Risk worker<br/>LightGBM] -->|block outgoing money| L
  K --> B[Spark<br/>bronze, silver, gold] --> I[(Iceberg)]
  S -->|settlement file| X[Reconciliation]
  P --> X
  P & S & K & I & X --> J{{hawk prove<br/>22 checks}}
  J --> U[Control Room<br/>React]
  R --> U
```

## Measured results

| What | Result | Details |
|---|---|---|
| Live drill: 100 duplicates, network faults, dead risk worker, mule ring, dead ledger | 3 of 3 mules blocked 26 s after the worker came back; 22 of 22 checks | [Phase 12](docs/PHASE12_RESULTS.md) |
| Break the Bank: 12 attack scenarios | 12 of 12 passed, all 22 checks after each | [Phase 8](docs/PHASE8_RESULTS.md) |
| Reconciliation, 32 injected faults of 8 kinds | all found, no false alarm | [Phase 5](docs/PHASE5_RESULTS.md) |
| Mule detection on later days | LightGBM caught 89% of mule account-days at 0.5% false alarms; rules caught 21% at 1% | [Phases 9-11](docs/PHASE9_TO_11_RESULTS.md) |
| Graph neural network | did not beat LightGBM, so it was dropped | [Phases 9-11](docs/PHASE9_TO_11_RESULTS.md) |
| 100,000 on-us payments, ledger alone | 263 a second, 0 deadlocks, books balanced | [Phase 2](docs/PHASE2_RESULTS.md) |
| Latency target, p99 under 100 ms | **not reliable**: 76-85 ms in two of three runs at 25 a second, 423 ms in the third. Missed at 50 a second and on a full laptop | [Load test](docs/LOADTEST.md) |

## Known limitations

- **I wrote the attacks.** The mule numbers show a fair method (time split, late labels, unseen patterns), not performance on real fraud.
- **The first stolen payment gets through.** Scoring happens after posting, so a broken model can never stop the bank.
- **Honest customers are sometimes blocked.** In one longer run it was 2 of 40.
- **One laptop, one copy of everything.** No failover, no login on the APIs. Everything listens on 127.0.0.1 only, and that is what keeps it safe.
- **AWS was one short run, not a service.** One machine passed all 12 scenarios and the live drill in about 30 minutes, on the second try, then deleted itself. [What happened](infra/aws/README.md#what-happened).
- Settlement is one simplified daily file. No disputes, chargebacks or holidays.

## Run it

Needs Docker Desktop (8 GB for its VM), Java 25, Node and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync --group risk
uv run hawk risk compare
cd web; npm ci; npm run build; cd ..
uv run hawk live
```

`risk compare` trains the model (about 8 minutes) and is needed once. Then open http://127.0.0.1:8070 and press the buttons.

| Command | What it does |
|---|---|
| `uv run hawk live --drill` | The scripted run. **Wipes Hawk's data first** |
| `uv run hawk prove` | Checks every paisa |
| `uv run hawk chaos` | All 12 attack scenarios, 1 to 2 hours. **Wipes first** |
| `uv run pytest` and `ledger\mvnw.cmd test` | Tests |

## Folders

| Folder | What is inside |
|---|---|
| `ledger/` | The bank: Java, Spring Boot, and the database rules in SQL |
| `src/hawk/` | Python: network simulator, reconciliation, the judge, attacks, data lake, risk model, live bank |
| `web/` | The page: React and TypeScript |
| `tests/`, `ledger/src/test/` | Tests |
| `schemas/`, `connect/` | Event formats and Debezium settings |
| `infra/aws/`, `loadtest/`, `observe/` | The AWS run, the load test, Prometheus and Grafana |

The code is commented in simple words. `CHANGE ME` marks settings you can change, `CAREFUL` marks lines that protect money. It was built with an AI assistant.

## Read more

| File | For |
|---|---|
| [LEARN.md](docs/LEARN.md) | **Start here.** The whole project from zero, phase by phase, in simple words: what was built, how it works, what broke, how to change it |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Design, rules and flows |
| [STATUS.md](docs/STATUS.md) | What is done, phase by phase, and every command |
| [INTERVIEW.md](docs/INTERVIEW.md) | Short answers to the hard questions |
| [decisions/](docs/decisions/) | Why each big choice was made |
| [BUILD_RULES.md](docs/BUILD_RULES.md) | Comment, learning and honesty rules |
