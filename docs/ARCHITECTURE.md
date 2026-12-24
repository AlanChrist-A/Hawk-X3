# Hawk X3: Core Architecture and System Design

**Status:** design v1, Nov 23, 2026. No code has been built yet.
**Everything is simulated.** No real money, real customers, real bank data or real UPI connection is ever used.

Numbers marked **[Target]** are goals we must measure. Numbers marked **[Estimate]** are planning guesses. Neither may go on a resume until measured.

---

## 1. What Hawk X3 is

Hawk X3 is a **mini digital bank with a provable money trail**. It records every UPI-style payment in a double-entry ledger, streams those records into a data platform, checks them against outside records, catches accounts moving stolen money, and proves the books still balance after we deliberately break the system.

**The one-line pitch:** *a simulated bank that can be crashed on purpose and still prove where every paisa went.*

### The four questions the system must answer

| Question | Part of the system that answers it |
|---|---|
| Where is every paisa right now? | Ledger |
| Do our records agree with the outside payment network? | Reconciliation engine |
| Is the data platform still correct after failures? | CDC pipeline, lakehouse and `hawk prove` |
| Which accounts look like money mules? | Risk engine |

### Hawk X3 vs Paisa-X

| | **Paisa-X** | **Hawk X3** |
|---|---|---|
| Simple idea | Picks the best road for a payment | The bank's record book and investigator |
| Plain explanation | "If one payment company is failing, it sends your payment through a working one" | "A mini bank I can crash on purpose, and it proves no money was lost" |
| Main question | Which gateway should this payment use? | Is all the money accounted for, and is any of it suspicious? |
| Hard problem | Good decisions during failure | Provable financial correctness end to end |
| Core engineering | Routing, circuit breakers, retries, webhooks | Double-entry accounting, concurrency, CDC, reconciliation |
| Main language | Python | Java for the ledger, Python for data and ML |
| Event publishing | Simple polling outbox relay | Debezium CDC from the Postgres log |
| Data | Parquet + DuckDB | Spark + Iceberg lakehouse |
| AI/ML | Bandit learning online | LightGBM + graph features for mule detection |
| Target roles | Payments backend, platform | Banking data, ledger, risk, data engineering |

**How they could connect later:** Paisa-X moves a payment. Hawk X3 can be the bank that records it. Version 1 keeps them independent, and Hawk's switch boundary (section 5) leaves room for a Paisa-X adapter.

### What is in and out of version 1

| In | Out (and why) |
|---|---|
| UPI-style person-to-person and person-to-merchant payments | NEFT, RTGS, cards, loans, interest |
| Payments inside our bank and to or from other simulated banks | Real NPCI or bank connections |
| Reversals and full refunds | Partial refunds, formal dispute workflow |
| Double-entry ledger, CDC, Kafka | Multi-currency (INR only) |
| Three-way reconciliation and settlement | Regulatory reporting |
| Spark + Iceberg lakehouse | Airflow and dbt (Spark SQL is enough here, and they cost RAM) |
| Fraud rules, LightGBM, graph-based mule detection | Drift retraining, PII Vault, AI copilot (designed as later add-ons, section 18) |
| Control Room page + Grafana | Customer banking app, login |
| Short on-demand AWS run | Always-on hosting, MSK, RDS, EMR |

---

## 2. The rules the system must never break (invariants)

An **invariant** is a statement that must always be true. These twelve drive the whole design. Each has an automated check.

| # | Invariant | Enforced by |
|---|---|---|
| H1 | Every journal's debits equal its credits | Deferred database constraint trigger |
| H2 | Posted ledger entries are never edited or deleted | Triggers + database permissions |
| H3 | Money is always whole paise, above zero | `BIGINT` + `CHECK` |
| H4 | One idempotency key creates at most one payment | Primary key |
| H5 | One network reference (RRN) posts at most once | Unique index |
| H6 | A customer balance never goes below zero | `CHECK` + row lock |
| H7 | Every stored balance equals the sum of its entries | Trigger, verified by `hawk prove` |
| H8 | Only allowed payment state changes can happen | State machine + conditional update |
| H9 | Every ledger change has its event, and no event exists without its change | Transactional outbox + Debezium |
| H10 | Consumers see each account's entries with no missing sequence number | Per-account sequence |
| H11 | Clearing balances equal unsettled payments plus open breaks | `hawk prove` |
| H12 | Lakehouse gold totals equal ledger totals | `hawk prove` |

**An honest limit:** Hawk X3 proves correctness inside this simulation, against the failures we inject. It does not prove the code is free of all bugs, and it is not a certified banking system.

---

## 3. High-level architecture

```
   Bank Simulator (customers, merchants, normal traffic, mule rings)
              │ POST /v1/payments (with Idempotency-Key)
              ▼
┌──────────────────────────────────────┐  HTTP   ┌─────────────────────────┐
│ LEDGER SERVICE (Java, Spring Boot)   │────────►│ UPI SWITCH SIMULATOR    │
│ Payments · Posting · Recovery        │◄────────│ Other banks, faults     │
└───────┬──────────────────────────────┘         │ Holds network TRUTH     │
        │ one transaction                        │ Creates settlement file │
        ▼                                        └───────────┬─────────────┘
┌──────────────────────────────────────┐                     │
│ POSTGRES (source of truth)           │                     │ switch log +
│ journals · entries · balances · outbox│                    │ settlement file
└───────┬──────────────────────────────┘                     │
        │ write-ahead log (WAL)                              │
        ▼                                                    │
┌──────────────────────────────────────┐                     │
│ DEBEZIUM on Kafka Connect            │                     │
│ Outbox Event Router                  │                     │
└───────┬──────────────────────────────┘                     │
        ▼                                                    │
┌──────────────────────────────────────┐                     │
│ KAFKA (one node, KRaft mode)         │                     │
└───┬──────────────────┬───────────────┘                     │
    ▼                  ▼                                     ▼
┌─────────────┐  ┌─────────────────┐              ┌────────────────────┐
│ RISK WORKER │  │ SPARK STREAMING │              │ RECONCILIATION     │
│ Features    │  │ Bronze → Silver │              │ Ledger vs switch   │
│ LightGBM    │  │ → Gold          │              │ vs settlement file │
│ Alerts      │  │ Iceberg tables  │              └─────────┬──────────┘
└──────┬──────┘  └────────┬────────┘                        │
       │                  └───────────────┬─────────────────┘
       │                                  ▼
       │                     ┌───────────────────────────┐
       │                     │ hawk prove (final judge)  │
       │                     └─────────────┬─────────────┘
       ▼                                   ▼
┌───────────────────────────────────────────────────────┐
│ CONTROL API + CONTROL ROOM (React) · Grafana          │
│ Money flow, breaks, alerts, chaos buttons, proof      │
└───────────────────────────────────────────────────────┘
```

### Why it is built this way

| Decision | Choice | Why | Rejected option |
|---|---|---|---|
| Source of truth | **Postgres** | Transactions and constraints protect money | Kafka as truth: it cannot enforce balances |
| Ledger language | **Java 25 + Spring Boot 4** | Common in banks and fintech backends, strong concurrency tools | Python: fine, but misses the Java signal |
| Database access | **Plain SQL (`JdbcClient`)** | Every lock and query stays visible and teachable | JPA/Hibernate hides the SQL that matters most |
| Service style | **Modular monolith + small workers** | One person, one laptop, clear module borders | Microservices add network failures and RAM |
| Reliable events | **Outbox + Debezium** | The event commits with the money, and Debezium reads the database log | Direct Kafka write can lose events in a crash |
| Why outbox and not raw table CDC | **Business events** | Consumers get a stable contract instead of our private table layout | Raw CDC ties every consumer to our schema |
| Switch | **Separate service** | The ledger cannot "cheat" by reading the truth | Function calls inside the ledger |
| Reconciliation | **Independent, read-only** | The checker must not share the code it checks | Built into the ledger |
| Lakehouse | **Spark + Iceberg** | Directly matches bank data-platform roles | DuckDB alone: simpler, but misses the skill |
| Local storage | **Local files + Iceberg JDBC catalog** | Saves RAM and needs no extra service | MinIO: its community repository is archived |
| Risk | **Asynchronous** | A broken model must never stop payments | Blocking every payment on an ML call |

**Dependency rule:** if Kafka, Debezium, Spark, risk workers or dashboards die, **payments continue**. Only Postgres and the ledger are required. If the switch is down, payments inside our bank continue and outward payments are rejected or stay safely pending.

---

## 4. Accounting design (the heart of the project)

### 4.1 Double-entry in simple terms

Every money movement is written in **two places**. One account is **debited** and another is **credited** for the same amount. A group of entries for one business event is a **journal**.

From the bank's view, **a customer's deposit is a liability**, because the bank owes that money to the customer. So crediting a customer increases their balance, and debiting reduces it.

### 4.2 Chart of accounts

| Code | Account | Type | Meaning |
|---|---|---|---|
| 1000 | `RBI_SETTLEMENT` | Asset | The bank's simulated money at the central bank |
| 1200 | `UPI_INWARD_RECEIVABLE` | Asset | Money other banks owe us for credits we already gave customers |
| 1900 | `RECON_SUSPENSE` | Asset | Temporary holding place for unexplained differences |
| 2000 | Customer accounts | Liability | Money we owe customers |
| 2100 | Merchant accounts | Liability | Money we owe merchants |
| 2200 | `UPI_OUTWARD_CLEARING` | Liability | Money taken from customers and owed to the network |
| 4100 | `RECON_GAIN` | Income | Phase 5: extra settled money we could not return, written off |
| 5100 | `RECON_LOSS` | Expense | Phase 5: settled money we could not recover, written off |

### 4.3 Journal recipes

| Business event | Debit | Credit |
|---|---|---|
| Opening deposit (simulated) | 1000 RBI Settlement | Customer |
| Payment inside our bank | Sender | Receiver |
| Outward UPI payment | Sender | 2200 Outward Clearing |
| Outward payment reversed | 2200 Outward Clearing | Sender |
| Inward UPI payment | 1200 Inward Receivable | Receiver |
| Refund inside our bank | Merchant | Customer |
| Refund of an outward payment (arrives as a new linked inward payment with its own RRN) | 1200 Inward Receivable | Original sender |
| Settlement | 2200 (outward total) | 1200 (inward total), and 1000 for the net |
| Settlement with reconciliation (Phase 5) | 2200 (matched outward), 1900 if the file paid more than we can explain | 1200 (matched inward), 1000 for the file's real net, 1900 if the file paid less than we can explain |
| Difference found in settlement | 1900 Suspense, or the reverse | The account being corrected |
| Write-off of a break (Phase 5) | 5100 Recon Loss, or 1900 | 1900, or 4100 Recon Gain |

**Settlement example:** we sent Rs 10,000 out and received Rs 7,000 in. Only the net Rs 3,000 leaves the bank.

```
DR 2200 Outward Clearing     10,000
   CR 1200 Inward Receivable        7,000
   CR 1000 RBI Settlement           3,000
```

### 4.4 Avoiding the hot-account trap

Every outward payment touches account 2200. If each payment locked that row, all payments would wait in one line. So:

- **Customer and merchant accounts** have a locked running balance and sequence number.
- **System accounts** take no row lock. Their balance is calculated from entries, with periodic checkpoints.

This is a common interview topic called the **hot account problem**.

---

## 5. Core logic: the payment flow

### 5.1 Three payment types

| Type | Example | Network needed? |
|---|---|---|
| **On-us** | Our customer pays another customer of our bank | No |
| **Outward** | Our customer pays someone at another bank | Yes |
| **Inward** | Someone at another bank pays our customer | Arrives from the switch |

### 5.2 On-us payment

```
Caller          Ledger Service                 Postgres
  │ POST /payments  │                              │
  │────────────────►│ BEGIN                        │
  │                 │ Save idempotency key         │
  │                 │ Lock both accounts in ID order
  │                 │ Check status and funds       │
  │                 │ Insert payment, journal, 2 entries
  │                 │ Update balances, add outbox events
  │                 │ COMMIT ─────────────────────►│
  │◄────────────────│ POSTED                       │
```

### 5.3 Outward payment

```
Caller       Ledger Service            Postgres            UPI Switch
  │ POST          │                        │                    │
  │──────────────►│ TX1: key, lock, debit  │                    │
  │               │ sender → 2200, PENDING │                    │
  │               │───────────────────────►│                    │
  │               │ Call switch, RRN = idempotent reference     │
  │               │────────────────────────────────────────────►│
  │               │◄────────────────────────────────────────────│
  │               │ TX2: POSTED, or REVERSED with a new journal │
  │               │───────────────────────►│                    │
  │◄──────────────│ result                 │                    │
```

**The two most important rules:**

1. **Debit first, then call the switch.** If we crash after the call, the saved `PENDING` payment tells recovery to go and check.
2. **Never hold a database transaction during a network call.** One slow switch would otherwise hold locks and freeze the bank.

### 5.4 Payment state machine

```
          ┌────────────► POSTED ───────► REFUNDED (final)
          │                ▲
(new) ────┼─► PENDING ─────┤
          │       │
          │       └────────► REVERSED (final)
          │
          └────────────► FAILED (final, no money moved)
```

| State | Meaning | Journal written |
|---|---|---|
| `PENDING` | Sender debited, network result not known yet | Debit to clearing |
| `POSTED` | Payment succeeded | None for outward (already debited), full journal for on-us and inward |
| `FAILED` | Rejected before money moved | None |
| `REVERSED` | Pending payment was undone | Mirror journal |
| `REFUNDED` | Successful payment returned | New refund journal |

History is never edited. A reversal is a **new** journal that cancels the old one.

### 5.5 Resolving an unknown result

A timeout does **not** mean failure. The money may have moved.

```
Switch call times out → payment stays PENDING
        ▼
Recovery asks switch for status (1s, 2s, 4s...)
        ├─ SUCCESS ───────► POSTED
        ├─ FAILED ────────► REVERSED
        └─ NOT_FOUND
              ▼ wait until the safe window passes
           Send VOID(rrn)
              ├─ VOIDED ──────────► REVERSED
              ├─ ALREADY_SUCCESS ─► POSTED
              └─ No answer ───────► stay PENDING, alert after time limit
```

**Why VOID:** "not found" may only mean the request is still travelling. VOID tells the switch to reject that reference forever, so we cannot refund the customer and then have the original payment land.

Recovery claims jobs with `FOR UPDATE SKIP LOCKED` and pushes each claimed payment's next check into the future (a lease with backoff), so two workers never process the same payment. Finishing a payment is a conditional update (`WHERE state = 'PENDING'`), so the live request and recovery can never both finish it.

### 5.6 Idempotency

| Situation | Response |
|---|---|
| New key | Create the payment |
| Same key, same body, finished | Return the payment's **current** state (so a retry of a `PENDING` outward payment shows its final result; decision 0005) |
| Same key, same body, in progress | `409` with `Retry-After` |
| Same key, **different** body | `422`, because this is a caller bug |

`INSERT ... ON CONFLICT DO NOTHING` lets the database choose exactly one winner.

### 5.7 Concurrency and deadlocks

Imagine A pays B while B pays A. If each locks its own account first, both wait forever. That is a **deadlock**.

**Fix:** always lock accounts in ascending ID order:

```sql
SELECT id, balance_paise, status
FROM account_balances
WHERE id IN (:from_id, :to_id)
ORDER BY id
FOR UPDATE;
```

### 5.8 Crash map

We inject a crash at each point and then run `hawk prove`.

| Crash happens | What is left behind | How it recovers |
|---|---|---|
| During TX1 | Nothing, transaction rolled back | Caller retries safely |
| After TX1, before switch call | `PENDING` payment | Status check finds nothing, VOID, reverse |
| After switch took it, before TX2 | `PENDING` payment | Status check finds success, post |
| After TX2, before reply | Finished payment | Retry returns saved response |
| Debezium down | WAL builds up | Resumes from its saved log position |
| After Kafka write, before Debezium saves offset | Event may be sent again | Consumers drop it by `event_id` |
| Risk worker mid-batch | Uncommitted offset | Replays, account sequence drops duplicates |
| Spark mid-batch | Uncommitted Iceberg snapshot | Restarts from checkpoint |
| Reconciliation mid-run | Incomplete run | New run for the same file replaces it |

---

## 6. Database design

```sql
-- Sketch only. The final migrations will have a simple comment on every line.

CREATE TABLE accounts (
  id            UUID PRIMARY KEY,
  code          TEXT UNIQUE,                  -- system account code such as 2200
  kind          TEXT NOT NULL CHECK (kind IN ('CUSTOMER','MERCHANT','SYSTEM')),
  normal_side   CHAR(1) NOT NULL CHECK (normal_side IN ('D','C')),
  status        TEXT NOT NULL DEFAULT 'ACTIVE'
                CHECK (status IN ('ACTIVE','DEBIT_BLOCKED','CLOSED')),
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE account_balances (               -- customer and merchant accounts only
  account_id     UUID PRIMARY KEY REFERENCES accounts(id),
  balance_paise  BIGINT NOT NULL CHECK (balance_paise >= 0),   -- enforces H6
  last_seq       BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE payments (
  id            UUID PRIMARY KEY,
  rrn           TEXT UNIQUE,                  -- network reference, enforces H5
  type          TEXT NOT NULL CHECK (type IN ('ON_US','OUTWARD','INWARD')),
  original_payment_id UUID REFERENCES payments(id),  -- set when this payment refunds another
  from_account  UUID REFERENCES accounts(id),
  to_account    UUID REFERENCES accounts(id),
  amount_paise  BIGINT NOT NULL CHECK (amount_paise > 0),      -- enforces H3
  state         TEXT NOT NULL,
  next_check_at TIMESTAMPTZ,
  version       INT NOT NULL DEFAULT 0,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE journals (
  id          UUID PRIMARY KEY,
  payment_id  UUID REFERENCES payments(id),
  kind        TEXT NOT NULL,                  -- DEBIT, REVERSAL, REFUND, SETTLEMENT...
  posted_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (payment_id, kind)                   -- the same step cannot post twice
);

CREATE TABLE ledger_entries (
  id             UUID PRIMARY KEY,
  journal_id     UUID NOT NULL REFERENCES journals(id),
  account_id     UUID NOT NULL REFERENCES accounts(id),
  side           CHAR(1) NOT NULL CHECK (side IN ('D','C')),
  amount_paise   BIGINT NOT NULL CHECK (amount_paise > 0),
  account_seq    BIGINT,                      -- no gaps per customer or merchant account
  balance_after  BIGINT,
  posted_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (account_id, account_seq)
);

CREATE TABLE outbox (                         -- column names follow Debezium's router
  id             UUID PRIMARY KEY,
  aggregatetype  TEXT NOT NULL,               -- chooses the Kafka topic
  aggregateid    TEXT NOT NULL,               -- becomes the Kafka key
  type           TEXT NOT NULL,
  payload        JSONB NOT NULL,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

| Other table | Purpose |
|---|---|
| `idempotency_keys` | Request hash and saved response |
| `payment_transitions` | Append-only state history |
| `recon.runs`, `recon.items`, `recon.breaks` | Reconciliation results and break ageing |
| `settlement.files`, `settlement.items` | Imported settlement files |
| `risk.account_features`, `risk.alerts`, `risk.model_versions` | Live risk state |

### Database guards

| Guard | How it works |
|---|---|
| Balanced journal (H1) | A `DEFERRABLE INITIALLY DEFERRED` trigger checks debits = credits **at commit** |
| Append-only (H2) | Triggers reject `UPDATE`, `DELETE` and `TRUNCATE`. The app role also lacks permission |
| Balance sync (H7) | A trigger updates the balance and assigns `account_seq` when an entry is inserted |
| Least privilege | Separate roles for ledger, CDC, reconciliation, risk and read-only dashboards |
| Separate truth | The switch keeps its log in its own `switch_sim` database, which survives restarts. The ledger role cannot read it |
| Outbox cleanup | Old rows are removed only after `hawk prove` confirms they reached Kafka and bronze |

---

## 7. API

### Ledger Service

| Method and path | Purpose |
|---|---|
| `POST /v1/accounts` | Create a simulated account |
| `GET /v1/accounts/{id}` | Balance and status |
| `GET /v1/accounts/{id}/statement` | Entries in sequence order |
| `POST /v1/payments` | Create a payment (needs `Idempotency-Key`) |
| `GET /v1/payments/{id}` | Status and journals |
| `POST /v1/payments/{id}/refund` | Full refund of an on-us payment (outward refunds arrive from the switch as linked inward payments) |
| `POST /internal/switch/inward` | Receive an inward payment |
| `POST /internal/settlement/post` | Post an accepted settlement |
| `POST /internal/adjustments` | Correct a break with a new journal, needs a reason |
| `POST /internal/accounts/{id}/restrict` | Block debits after a risk alert |
| `GET /healthz`, `/readyz`, `/metrics` | Health and metrics |

### UPI Switch Simulator

| Method and path | Purpose |
|---|---|
| `POST /sim/upi/pay` | Send a payment to another bank |
| `GET /sim/upi/status/{rrn}` | Status inquiry |
| `POST /sim/upi/void/{rrn}` | Block a reference forever |
| `POST /sim/settlement/close` | Close a cycle and create its file |
| `POST /sim/admin/faults` | Inject a failure (private network only) |
| `GET /sim/admin/truth` | True network log, used **only** by `hawk prove` |

---

## 8. Event pipeline

### 8.1 Kafka topics

One node means replication factor 1, which is a known local limit.

| Topic | Key | Partitions | Content |
|---|---|---:|---|
| `hawk.ledger.payments.v1` | `payment_id` | 3 | Payment state changes |
| `hawk.ledger.entries.v1` | `account_id` (`journal_id` for system accounts) | 3 | Ledger entries, in order per customer or merchant account |
| `hawk.risk.alerts.v1` | `account_id` | 1 | Risk alerts |
| ~~`hawk.dlq.v1`~~ | | | Replaced in Phase 7 by the Iceberg table `hawk.bronze.dlq` ([Decision 0009](decisions/0009-bronze-lakehouse.md)) |

### 8.2 Event envelope

```json
{
  "event_id": "time-sorted unique ID, same as the outbox row",
  "event_type": "ledger.entry.posted",
  "schema_version": 1,
  "occurred_at": "when it happened",
  "payment_id": "...",
  "journal_id": "...",
  "account_id": "...",
  "account_seq": 42,
  "amount_paise": 12550,
  "side": "D",
  "trace_id": "..."
}
```

Events carry **account IDs only**, never names or phone numbers. Schemas live in the repo as JSON Schema, and CI fails if a change would break old events. A Schema Registry is skipped to save RAM. (Phase 8: `tests/lake/test_schema_compat.py` compares each contract with its frozen first version; Flyway V8 added the first optional field, `currency`.)

### 8.3 Delivery guarantee

Debezium and Kafka give **at-least-once** delivery here: an event is not lost, but may arrive twice. We get a correct final result by making consumers **idempotent**.

| Consumer | Duplicate handling | Gap handling |
|---|---|---|
| Risk Worker | Ignore if `account_seq <= last_seq` | Pause that account, hold later events, alert; resume when the missing event arrives |
| Spark silver | `MERGE` by `event_id` | Quality check fails the batch report |
| `hawk prove` | Counts unique events | Reports every missing event |

**Measured in Phase 4:** after a Kafka Connect crash, per-account order in Kafka is **not** guaranteed. The restarted task replays from its last saved position, so a missing event can arrive after newer ones. The kill test saw 157 such temporary gaps, and all of them healed. That is why consumers hold and pause instead of assuming order. Exactly-once source delivery (KIP-618) could remove these gaps, at extra cost.

### 8.4 Debezium safety

A Postgres **replication slot** keeps WAL until Debezium reads it. If Debezium stays down, WAL can fill the disk. So we:

- alert on slot lag,
- cap retained WAL with `max_slot_wal_keep_size`,
- document the recovery path if the slot is lost, which is a re-snapshot followed by `hawk prove`.

---

## 9. Reconciliation engine (the signature feature)

**Reconciliation** means checking that different records of the same money agree. Hawk compares three independent sources:

```
Ledger (what we believe) ─┐
Switch log (what network saw) ─┼─► Match by RRN ─► Classify ─► Breaks ─► Report
Settlement file (what was paid) ┘
```

### 9.1 Decision table

| Ledger | Switch | Settlement | Result |
|---|---|---|---|
| Posted | Success | Yes, same amount | `MATCHED` |
| Reversed or failed | Failed, voided or absent | No | `MATCHED` (no money moved) |
| Posted or pending | Success | Not yet, within window | `TIMING` (carried to next cycle) |
| Posted | Success | Missing after window | `MISSING_IN_SETTLEMENT` |
| Posted | Absent or failed | Yes or no | `MISSING_IN_NETWORK` |
| Absent | Success | Yes or no | `MISSING_IN_LEDGER` |
| Absent | Absent | Yes | `UNKNOWN_SETTLEMENT` |
| Posted | Success | Different amount | `AMOUNT_MISMATCH` |
| Reversed or failed | Success | Yes or no | `STATUS_MISMATCH` |
| Same RRN appears twice in any source | any | any | `DUPLICATE` |

On-us payments never touch the network, so they are checked by `hawk prove` and not by this table.

### 9.2 Rules

1. **Read-only.** Reconciliation never changes the ledger.
2. **Repeatable.** The file's SHA-256 hash identifies it, so importing it twice does not double-count.
3. **Control totals first.** Count and sum are checked before matching. A corrupt file is rejected.
4. **Every break has an owner state:** `OPEN`, `AUTO_CLEARED` (a timing item matched later), `ADJUSTED` or `WRITTEN_OFF`.
5. **Fixes are new journals** through the adjustment endpoint, with a required reason.
6. **Every break tracks its age,** because old breaks are the risky ones.

### 9.3 How we measure it

The simulator writes a hidden **fault manifest** listing each injected fault. Reconciliation never sees it. Afterwards we compare and report **precision and recall per break type**.

### 9.4 Settlement cycles

Real UPI settles in multiple net cycles per day. Hawk uses a simplified version with a configurable cycle count **[CHANGE ME, default 1 per simulated day]**.

---

## 10. `hawk prove`, the final judge

This is the command behind the demo. It is written separately from the ledger, reads the data, and **exits with an error** if any check fails.

> **Built in Phase 6 ([Decision 0008](decisions/0008-hawk-prove-and-break-the-bank.md)):** `uv run hawk prove` runs 18 checks (P01-P18 in `src/hawk/prove/checks.py`) as the read-only login `hawk_audit`. `uv run hawk chaos` runs every scenario below that exists so far, with `hawk prove` after each one. Phase 7 ([Decision 0009](decisions/0009-bronze-lakehouse.md)) added P19 (every Kafka message in bronze exactly once) and P20 (every poison message in the DLQ with the right reason), and the Spark-kill and poison scenarios. Phase 8 ([Decision 0010](decisions/0010-silver-gold-and-schema-evolution.md)) added P21 (silver equals the ledger, field for field) and P22 (H12, gold totals equal ledger totals), two more Spark kill points inside silver and gold, and the "add a schema field" scenario. Every row of both tables below is now built.

| Check | Must be |
|---|---:|
| Journals where debits differ from credits | 0 |
| Accounts whose balance differs from their entries | 0 |
| Accounts below zero | 0 |
| RRNs posted more than once | 0 |
| Illegal state transitions | 0 |
| Outbox events missing from Kafka or bronze | 0 |
| Per-account sequence gaps | 0 |
| Network successes with no ledger record and no open break | 0 |
| Clearing balance minus (unsettled payments + open breaks) | 0 paise |
| Gold totals minus ledger totals | 0 paise |
| Total assets minus total liabilities | 0 paise |

### "Break the Bank" chaos scenarios

| Scenario | What it proves |
|---|---|
| Kill ledger during a payment | Crash recovery |
| Switch timeout after money moved | Unknown result handling |
| Fire the same payment 100 times | Idempotency |
| Opposite transfers at the same time | Deadlock prevention |
| Kill Debezium | CDC resume |
| Restart Kafka | Durable events |
| Duplicate and reorder consumer events | Idempotent consumers |
| Kill Spark mid-batch | Checkpoint recovery |
| Send a poison event | Dead-letter handling |
| Add a schema field | Safe schema evolution |
| Delay, corrupt or duplicate a settlement file | Reconciliation safety |
| Drop or change settlement rows | Break detection |

---

## 11. Lakehouse

### 11.1 Layers

```
BRONZE  Raw Kafka events, unchanged, with topic, partition and offset
   ▼    validate, remove duplicates, send bad records to DLQ
SILVER  One clean row per entry and per payment
   ▼    aggregate
GOLD    Daily balances, money flow, settlement position,
        break summary, risk training features
```

> **Built in Phase 7 ([Decision 0009](decisions/0009-bronze-lakehouse.md)):** bronze. `hawk.bronze.events` keeps every Kafka message unchanged with `valid` / `reject_reason`; bad ones are also copied to `hawk.bronze.dlq`.
>
> **Built in Phase 8 ([Decision 0010](decisions/0010-silver-gold-and-schema-evolution.md)):** silver (`entries`, `payment_events`, `payments`) and gold (`daily_account_movement`, `daily_money_flow`, `daily_payments`), by India business day, plus `hawk.quality.checks`. Settlement position and break summary are not in gold yet: recon does not publish events, and gold must stay rebuildable from bronze alone. Risk features come in Phase 10.

### 11.2 How Spark avoids double-counting

1. Spark saves its Kafka position in a **checkpoint**.
2. Each micro-batch commits to Iceberg as one atomic **snapshot**.
3. Bronze stores each Kafka offset once: a replayed batch is skipped by its snapshot tag `hawk.ingest-batch` (Phase 7). Duplicates Debezium itself sent (two offsets, one event) stay in bronze.
4. Silver uses `MERGE` by `event_id`, so replaying a batch changes nothing (Phase 8). Each batch is first cut to one copy per `event_id`, because Debezium may send an event twice.
5. Gold is rebuilt for affected dates, so late events are included (Phase 8: one atomic `overwrite` of exactly those India business days per table).

### 11.3 Running it on a small laptop

Spark uses `Trigger.AvailableNow`: it **catches up on all new Kafka events, commits, and exits**. It is still Structured Streaming with checkpoints, but it does not hold RAM all day. On AWS it can run continuously for a short test.

**Iceberg catalog:** JDBC catalog in Postgres locally, AWS Glue in the cloud. **Storage:** local files locally, S3 in the cloud. Only configuration changes.

**Time travel:** each `hawk prove` report records the Iceberg snapshot ID, so any past proof can be re-run against the exact data it saw.

### 11.4 Data quality checks

Unique event IDs, valid state paths, positive amounts, every journal balanced, no sequence gaps, event counts match Postgres, and gold totals match silver.

> **Built in Phase 8:** 13 checks run inside every lake run and are saved in `hawk.quality.checks`. "Event counts match Postgres" is the judge's job, not the pipeline's: `hawk prove` P21 compares silver with the ledger row for row, and P22 compares gold with the ledger total for total.

---

## 12. Risk engine: fraud and mule rings

> **Update, Dec 2, 2026 ([Decision 0003](decisions/0003-gnn-mule-detection-shadowgraph.md)):** the separate "ShadowGraph" idea is merged in here. Phase 11 adds a GNN challenger, such as GraphSAGE, against LightGBM with graph features, and it is judged on held-out mule patterns. Phase 12 adds a money-trail map to the Control Room. GNN scoring runs in small batches, not per payment.

A **money mule** is an account used to receive stolen money and pass it on quickly. Mules are often connected, so looking at one payment at a time misses the pattern.

### 12.1 Simulated attack patterns

| Pattern | Behaviour | Used for |
|---|---|---|
| Fan-in collector | Many victims pay one account | Training |
| Rapid pass-through | Money arrives and leaves within minutes | Training |
| Layering chain | Money hops through several accounts | Training |
| Smurfing | Many small payments below a limit | Training |
| Circular flow | Money loops back through a ring | **Held out** |
| Dormant activation | Quiet account suddenly moves money | **Held out** |

Held-out patterns never appear in training, so we can test how well the model handles something new.

**The honest limit:** we wrote these attacks ourselves. Results prove the pipeline and method, not real-world fraud performance.

### 12.2 Detection layers

```
Ledger entries from Kafka
      ▼
Point-in-time features (velocity, pass-through, new counterparties)
      ▼                         ┌───────────────────────────┐
Rules (fast, explainable)       │ Graph job every N minutes │
      ▼                         │ Fan-in, fan-out, 2-hop,   │
LightGBM risk score ◄───────────│ cycles, ring size         │
      ▼                         └───────────────────────────┘
SHAP top 3 reasons
      ▼
Alert ─► optional debit block on the account
```

### 12.3 Features

| Group | Examples |
|---|---|
| Velocity | Payments and amount in the last 1 hour and 24 hours |
| Pass-through | Share of incoming money sent out within 30 minutes |
| Behaviour | Amount vs own average, account age, time of day |
| Counterparties | Unique senders and receivers, new-payee share |
| Graph | Fan-in, fan-out, 2-hop reach, cycle membership, component size |

### 12.4 Preventing leakage

**Data leakage** means the model accidentally sees the future.

1. Features use only events **before** the scoring time.
2. Each graph snapshot has an `available_at` time, and scoring may use only snapshots already available.
3. Labels arrive after a **simulated delay**, like real complaints and chargebacks.
4. Train, validation and test are split **by time**.
5. Live scoring and training call the **same pure feature functions**, which prevents **training-serving skew**.

### 12.5 Evaluation

| Metric | Why |
|---|---|
| Recall at 1% false-alarm rate | How much fraud we catch while bothering few honest customers |
| PR-AUC | Better than accuracy when fraud is rare |
| Precision in the top alerts | Investigators can review only so many |
| Time to detect | Mule money leaves quickly |
| Simulated money exposed | Business impact |
| Held-out pattern recall | Ability to handle new attacks |

The model must beat the rules on later data. If it does not, we report that honestly and keep the rules.

### 12.6 What a risk alert can do

- It may set `DEBIT_BLOCKED`, which stops future outgoing payments. This is reversible.
- It can **never** move, reverse or change money.
- If the risk system is down, payments continue, and scoring catches up from Kafka.

**Trade-off:** scoring after posting means the first payment in an attack can go through. Blocking before payment is safer but puts ML in the critical path, so it is left out of version 1.

---

## 13. Control Room and observability

> **Redesigned Dec 23, 2026:** the page is now an airport ([DESIGN.md](../DESIGN.md)). Visitors build their own simulation from 7 kinds of trouble with their own settings (`POST /api/run`), and can follow one payment through the books (`GET /api/payment/{id}`).
>
> **Built in Phase 12, with two differences:** the page has 7 kinds of trouble, not one per scenario (all 12 run with `uv run hawk chaos`), and it does not show Spark snapshots (`uv run hawk lake show` does).

**Control Room (React, TypeScript, Vite, Server-Sent Events):** one page with

1. Live money flow between customers, clearing and the network.
2. Chaos buttons from section 10.
3. Pipeline health: Debezium lag, Kafka lag, Spark snapshot.
4. Reconciliation breaks by type and age.
5. Mule-ring graph with alert reasons.
6. The final **"Ledger Balanced"** proof, listing every check.

The public version runs a **small model of the bank in the browser** (`web/src/sim.ts`), so visitors can break it themselves. It is labelled as a model: three plain rules replace the trained risk model, and it runs 10 checks instead of 22. The **recorded run** of the real bank is one click away. Both cost nothing and need no backend.

**Grafana + Prometheus:** payment rate, p50/p99 latency, lock waits, WAL lag, consumer lag, breaks, alerts and memory. These run in an optional profile to save RAM.

Every request carries a `trace_id` through logs and events, so one payment can be followed end to end.

---

## 14. Complete technology stack

| Layer | Tool | Used for |
|---|---|---|
| Ledger language | **Java 25 (LTS)** | Money-critical service |
| Ledger framework | **Spring Boot 4.x**, `JdbcClient`, HikariCP | API and database access |
| Migrations | **Flyway** | Versioned database changes |
| Java tests | JUnit 5, **jqwik**, Testcontainers | Unit, property and integration tests |
| Data and tooling language | **Python 3.12**, `uv` | Simulator, reconciliation, risk, proof |
| Python services | FastAPI, Pydantic v2, psycopg 3 | Switch and Control API |
| Database | **PostgreSQL 16** | Source of truth |
| CDC | **Debezium** + Outbox Event Router on Kafka Connect | Reliable events |
| Streaming | **Apache Kafka**, KRaft mode | Event backbone |
| Processing | **Apache Spark 4.1** Structured Streaming, PySpark | Lakehouse |
| Table format | **Apache Iceberg** | Atomic commits and time travel |
| ML | **LightGBM**, scikit-learn, **NetworkX**, **SHAP**, MLflow | Risk engine |
| Frontend | React, TypeScript, Vite, SSE | Control Room |
| Observability | Prometheus, Grafana, structured JSON logs | Metrics and tracing |
| Python tests | pytest, Hypothesis | Unit and property tests |
| Load test | k6 | Throughput and latency |
| Packaging | Docker Compose with profiles | One-command run |
| CI/CD | GitHub Actions | Tests, schema checks, images |
| Cloud | AWS: EC2, ECR, S3, Glue, Athena, IAM, KMS, SSM, CloudWatch, Budgets | Short on-demand run |
| Infrastructure as code | **Terraform** | Create and destroy everything |

**Version rule:** Phase 0 pins exact, mutually compatible versions in one file. As of Nov 2026, sources confirm Spring Boot 4.1 supports Java 25 and Iceberg 1.11+ supports Spark 4.1. The current Debezium line and its Kafka compatibility must be confirmed on its release page. Spark runs in its own container, so it can use the Java version Spark supports even though the ledger uses Java 25.

### RAM budget [Estimate, measured in Phase 0]

Your laptop has 15.8 GB total and about 4 GB free. The whole system **cannot** run at once, so Docker Compose uses profiles with a **3.5 GB** cap.

| Service | Limit | `core` | `lake` | `risk` | `demo` |
|---|---:|:---:|:---:|:---:|:---:|
| Postgres | 350 MB | ✓ | ✓ | ✓ | ✓ |
| Kafka | 800 MB | ✓ | ✓ | ✓ | ✓ |
| Kafka Connect + Debezium | 700 MB | ✓ | | ✓ | ✓ |
| Ledger Service | 400 MB | ✓ | | ✓ | ✓ |
| Switch Simulator | 120 MB | ✓ | | ✓ | ✓ |
| Bank Simulator | 100 MB | ✓ | | ✓ | ✓ |
| Spark (runs, then exits) | 1,800 MB | | ✓ | | |
| Risk Worker | 350 MB | | | ✓ | |
| Control API | 120 MB | | | | ✓ |
| Prometheus + Grafana | 350 MB | | | | Optional |
| **Total** | | **2.5 GB** | **3.0 GB** | **2.8 GB** | **2.6-3.0 GB** |

Model training runs outside Docker with the stack stopped. If Phase 0 shows this does not fit, the fallback is GitHub Codespaces or a short-lived cloud VM.

---

## 15. Repository structure

```
Hawk-X3/
├── README.md
├── compose.yaml
├── versions.env                 # all pinned versions in one place
├── docs/
│   ├── ARCHITECTURE.md
│   ├── IMPLEMENTATION_PLAN.md
│   ├── BUILD_RULES.md
│   └── decisions/               # short "why we chose this" notes
├── ledger/                      # Java service
│   └── src/main/
│       ├── java/com/hawkx3/ledger/
│       │   ├── core/            # PURE logic: money, states, journal recipes
│       │   ├── service/         # payment flow and recovery
│       │   ├── repository/      # plain SQL
│       │   ├── api/             # HTTP layer
│       │   └── switchclient/    # talks to the switch
│       └── resources/db/migration/
├── src/hawk/                    # Python package
│   ├── switch/                  # UPI Switch Simulator
│   ├── simulator/               # customers, traffic, mule rings
│   ├── recon/                   # reconciliation engine
│   ├── prove/                   # hawk prove
│   ├── chaos/                   # Break the Bank
│   ├── lakehouse/               # bronze, silver, gold, quality
│   ├── risk/                    # features, graph, models, worker
│   └── control_api/             # Control Room backend
├── connect/                     # Debezium connector config
├── schemas/                     # event JSON Schemas
├── frontend/                    # Control Room
├── infra/                       # Terraform, Prometheus, Grafana
├── load/                        # k6 scripts
└── tests/                       # Python and cross-service tests
```

**Import rule, checked in CI:** `core/` may not import the database, HTTP or Kafka. Money and state logic stay pure and easy to test.

**Where to change things later:**

| To change | Edit |
|---|---|
| Add a payment type | State rules + one journal recipe |
| Add a break type | One rule in the reconciliation classifier |
| Add a chaos test | One file in `chaos/` |
| Add a fraud feature | One pure function in `risk/features` |
| Add a mule pattern | One generator in `simulator/` |
| Connect Paisa-X | One new adapter beside `switchclient/` |

---

## 16. Reliability and performance targets [Target]

| Measure | Target |
|---|---|
| `hawk prove` failures across all chaos scenarios | **0** |
| Same payment fired 100 times | Posts once |
| Debits minus credits after 100,000 payments | **0 paise** |
| On-us payment p99 on this laptop | Under 100 ms |
| Ledger-to-Kafka lag under normal load | Under 5 s |
| Injected settlement faults detected | Measured precision and recall by type |
| Fraud model | Must beat rules on later data |

---

## 17. What changes at real bank scale

| Today | At real bank scale |
|---|---|
| One Postgres | Replicas, partitioned tables, possibly sharding or a distributed SQL database |
| Hot-account workaround | Sub-accounts, batched posting |
| One Kafka node | At least 3 brokers, replication factor 3 |
| Local Spark | Managed Spark cluster |
| Simulated switch | Real NPCI connectivity and certification |
| Simple settlement | All official cycles, disputes and adjustments |
| Account IDs only | Real KYC, PII vault, encryption and access reviews |
| Batch graph job | Graph database or streaming graph features |
| Docker Compose | Kubernetes, multi-region disaster recovery |
| Portfolio project | Audits, regulation, change control, four-eyes approval |

---

## 18. Later add-ons (designed, not in version 1)

| Add-on | Where it plugs in | Done when |
|---|---|---|
| **PII Vault** | New service. Events already use IDs only | A scan finds no raw PII in analytics or logs |
| **Drift + retraining** | Reads gold features and delayed labels | A chart compares frozen vs retrained performance |
| **Investigator copilot** | Reads alerts and SHAP reasons | Faithfulness and injection-resistance results are reported |
| **Paisa-X link** | Adapter at the switch boundary | Paisa-X payments post and `hawk prove` passes |

---

## 19. Cloud deployment (short AWS run)

> **Built differently in Phase 13 ([infra/aws/README.md](../infra/aws/README.md)):** one EC2 machine, S3, IAM, SSM, Budgets and Terraform. The machine built its own images. **Not built:** ECR, OIDC login from GitHub, Glue, Athena, CloudWatch and an own KMS key. The lake used the same Postgres catalog as on the laptop.

**Goal:** prove the same system can be created, secured, run, measured and destroyed on AWS with code. It is **not** left running.

```
GitHub Actions ── OIDC (short-lived login, no stored keys) ──► AWS
      │ builds images
      ▼
     ECR
      │
      ▼
┌───────────────────────────────────────────────┐
│ One EC2 instance, no inbound ports            │◄── SSM Session Manager
│ Docker Compose: Hawk X3                       │
│ Auto-terminates after a fixed time limit      │
└───────┬──────────────────────────┬────────────┘
        │ IAM role                 │ logs, metrics
        ▼                          ▼
  S3 + Iceberg + Glue          CloudWatch
        ▼
     Athena (query gold tables)

Around it: Terraform · KMS · AWS Budgets
```

**Avoid:** NAT Gateway, MSK, RDS, EMR clusters and anything left running. Reuse the Paisa-X Terraform patterns. **[Verify current limits, credits and prices before creating anything]**

---

## 20. Main risks

| Risk | Plan |
|---|---|
| Too much for one person | Build in order. Stop-safe milestones after Phases 6, 8 and 12 |
| Laptop RAM | Compose profiles, catch-up Spark, measured in Phase 0 |
| Java is new | Small ledger, every line commented, one idea per phase |
| Debezium slot fills the disk | Lag alert and retention cap |
| Simulated fraud looks too easy | Held-out patterns, delayed labels, honest limits |
| Version conflicts | One pinned versions file, tested in Phase 0 |
| AI-written code you cannot explain | Decision notes, manual debugging, explain-backs |

**Sources checked Nov 23, 2026:** [Spring Boot system requirements](https://docs.spring.io/spring-boot/4.2-SNAPSHOT/system-requirements.html), [Iceberg releases](https://iceberg.apache.org/releases/), [Debezium releases](https://debezium.io/releases/3.4), [MinIO repository](https://github.com/minio/minio), [NPCI UPI settlement process](https://www.npci.org.in/PDF/npci/others/UPI-Settlement-Process.pdf), [Debezium outbox example](https://github.com/debezium/debezium-examples/blob/main/outbox/README.md)
