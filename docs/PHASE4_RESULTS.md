# Phase 4 Results: reliable event publishing

**Date:** Dec 4, 2026. **Result: passed.**

| Check | How to run it | Result |
|---|---|---|
| Java tests | `cd ledger`, then `.\mvnw.cmd clean test` | All 98 pass: the 91 from before plus 7 new outbox tests |
| Verifier tests | `uv run pytest tests/phase4 -q` | All 3 pass |
| Kill test | `uv run python -m hawk.phase4.kill_test` | Passed |

## 1. What was built

| Part | File | What it does |
|---|---|---|
| Outbox and triggers | [`V5__outbox_events.sql`](../ledger/src/main/resources/db/migration/V5__outbox_events.sql) | Writes one event per ledger entry and per payment state change, in the same transaction as the money |
| CDC login | the same file | `hawk_cdc` can stream the WAL and read `outbox`, nothing else. The publication `hawk_outbox_pub` covers only the outbox. |
| Connector | [`connect/hawk-outbox-connector.json`](../connect/hawk-outbox-connector.json) | Debezium plus the Outbox Event Router, writing to topics with 3 partitions |
| Event contracts | [`schemas/events/`](../schemas/events/) | JSON Schema for `ledger.entry.posted` v1 and `payment.state.changed` v1 |
| Verifying consumer | [`src/hawk/phase4/verifier.py`](../src/hawk/phase4/verifier.py) | Saves each batch first and commits the Kafka offset after. Ignores duplicates, checks `account_seq` for each account (pausing the account on a gap), checks payment version order and checks event shape. |
| Kill test | [`src/hawk/phase4/kill_test.py`](../src/hawk/phase4/kill_test.py) | Kills Debezium, Kafka and the verifier during traffic, then compares Postgres with Kafka |

## 2. Done-when checks (measured)

### Inside Postgres (`OutboxTest`, 7 tests)

| Check | Result |
|---|---|
| Every ledger entry has exactly one event, and every event has its entry | Passed |
| Each payment's latest event matches its current state and version | Passed |
| A rolled-back transaction (H1 refuses it) leaves no event behind | Passed |
| One account's events have `account_seq` 1 to 6 with no gap, and their IDs sort in time order | Passed |
| The app login cannot insert, read, update or delete outbox rows, and even the owner cannot edit or delete them | Passed |
| `hawk_cdc` reads only the outbox, and the publication holds only the outbox | Passed |

### Kill test, on the compose stack

During 2,120 on-us payments the test:
1. Hard-killed Debezium.
2. Hard-killed Kafka.
3. Hard-killed the verifier.

Each one stayed down for 6 seconds and was then restarted.

| Check | Result |
|---|---|
| Every committed event arrived | **Yes.** 10,080 outbox rows and 10,080 unique events in Kafka: 6,760 entry events and 3,320 payment events. **0 lost.** |
| No event exists without a commit | **0 invented** |
| Money keeps moving while the event pipeline is down | 173 payments were answered while Debezium was down, and 138 while Kafka was down |
| Duplicates | 4,838 duplicate deliveries, all ignored by `event_id`. This is at-least-once delivery working as designed. |
| A deliberate gap is detected | **Yes.** Forged events with seq 1, 2, 2 and 4 produced exactly one alert, "expected 3, got 4", and the account stayed paused. |
| Real accounts at the end | All 20 test accounts: the verifier's last seq equals Postgres's `last_seq`, with no open gaps |
| Temporary gaps | 157 gaps appeared and all healed; 297 events were held while their accounts were paused (see section 3, item 3) |

## 3. Failures met and fixed

1. **The test crashed on Connect's restart answer.** While Connect was starting, its status call returned an empty body, which is not JSON. The check now treats that as "not running yet".
2. **40 events were reported as "lost".** These were the deposit lines on system accounts, whose `balance_after` is null. Debezium's JSON expansion **drops fields that are null**, so the verifier rejected those events as badly shaped. Fix: nullable fields are no longer required in the schemas.
3. **Gaps really happened (the main lesson of this phase).** After a crash, Kafka held one account's events out of order, for example seq 32 before seq 28.
   - The Connect producer already sends one batch at a time, so retries were not the cause.
   - The cause: when the Connect task dies, some later batches are already in Kafka. The restarted task replays from its last saved position, so the missing events land later.
   - So after a crash Kafka gives no ordering guarantee per account.
   - Fix in the verifier: hold events that arrive early, keep the account paused, and move forward once the missing event arrives. Only a gap that never fills counts as a failure.
4. **The first run killed Kafka after the traffic had already finished.** Clients now keep sending until every kill has happened.
5. **A leftover ledger from the Phase 3 kill test was still running** and locked the jar file. I stopped it, and the kill test now stops its child processes even if it crashes.

## 4. Known limits

- At-least-once delivery only. Exactly-once source delivery (KIP-618) is not used.
- Outbox rows are never cleaned up yet. That waits for `hawk prove` (Phase 6).
- There is no Schema Registry, and no CI compatibility check on the schemas yet.
- `trace_id` is always null until Phase 13.
- The kill test assumes it starts from a fresh replication slot or one that has kept up. A slot lost to `max_slot_wal_keep_size` needs a re-snapshot.

## 5. Your part

- Summary in your own words, a 60-second explain-back, and one rewrite without AI. `check_seq()` in `verifier.py` is a good size.
- Explain-back topics:
  - What the dual-write problem is.
  - Why a trigger is better than Java for writing the outbox.
  - Why the key is `account_id`.
  - Why order can still break after a Connect crash, and how the verifier copes.
  - Why duplicates are fine but gaps are not.
