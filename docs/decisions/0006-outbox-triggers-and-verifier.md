# Decision 0006: Outbox written by triggers, checked by a Python verifier

**Date:** Dec 4, 2026. **Status:** accepted. You chose these options on the Phase 4 question card.

## Decision

1. **Postgres triggers write the outbox** (`V5__outbox_events.sql`):
   - Every new ledger entry writes one `ledger.entry.posted` event.
   - Every new payment, and every payment state move, writes one `payment.state.changed` event.
   - The trigger functions are `SECURITY DEFINER`. The app login has no rights on the outbox at all.
2. **Debezium reads only the outbox.** It uses its own login, `hawk_cdc`, which has `REPLICATION` and `SELECT` on `outbox` and nothing else. The publication is made by the migration, and the Outbox Event Router turns each row into one event. Each table maps to a topic and a key:

   | Table | Topic | Key |
   |---|---|---|
   | `entries` | `hawk.ledger.entries.v1` | `account_id`, or `journal_id` for system accounts |
   | `payments` | `hawk.ledger.payments.v1` | `payment_id` |

   Each topic has 3 partitions.
3. **Event IDs are UUIDv7** (time-sorted), built in SQL because Postgres 16 has no `uuidv7()`.
4. **A Python verifying consumer** (`src/hawk/phase4/verifier.py`):
   - Saves events to SQLite, and only then commits the Kafka offset.
   - Ignores duplicate `event_id`s.
   - Checks that `account_seq` goes 1, 2, 3 for each account. On a gap it records the gap and pauses that account.
   - Checks that a payment's `version` never goes backwards.
5. **Test split:** Java Testcontainers tests prove the outbox inside Postgres (`OutboxTest`). A Python kill test on the compose stack proves Kafka and Debezium (`src/hawk/phase4/kill_test.py`).

## Why

- **Triggers:** an event written by Java code can be forgotten by the next new code path. A trigger cannot be skipped: if the money commits, its event commits; if the money rolls back, so does the event. That is H9, enforced the same way as H1 and H7.
- **Outbox, not raw table CDC:** consumers get a stable contract (the files in `schemas/events/`) instead of our private table layout.
- **Keying by account:** one account's events stay in one partition, in `account_seq` order. A row lock on the account already makes commit order equal `account_seq` order.
- **Python verifier:** it reuses the Phase 0 save-then-commit pattern and needs no second Java service.

## Options not chosen

- **Java writes the outbox rows:** easier to read, but a missed call loses events silently.
- **Writing to Kafka directly from the ledger:** this is the dual-write problem. A crash between the database commit and the Kafka send loses the event, or creates an event for money that rolled back.
- **Kafka and Debezium inside the Java test suite:** about 1 GB more RAM and minutes added to every test run.

## Honest limits

- Delivery is **at-least-once**. Consumers must ignore duplicates by `event_id`.
- Outbox rows are never deleted yet. Cleanup will come after `hawk prove` confirms the rows arrived in Kafka (Phase 6).
- If Debezium stays down, the replication slot holds WAL. `max_slot_wal_keep_size=1GB` caps it. Past that the slot is lost, and the fix is a new snapshot followed by `hawk prove`.
- There is no Schema Registry. The JSON Schema files are the contract, and a CI compatibility check comes later.
- `trace_id` is always NULL until tracing arrives (Phase 13).
