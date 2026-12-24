# Decision 0001: Phase 0 stack and the consumer commit order

**Date:** Dec 2, 2026. **Status:** accepted.

## Decision

1. Pin exact versions in `versions.env`: Postgres 16.16, Kafka 4.3.2 (KRaft), Debezium 3.6.4.Final, Spark 4.1.4 and Iceberg 1.12.0.
2. Consumers turn Kafka auto-commit **off**. They save results first, then commit the Kafka offset, and drop duplicates by a unique ID.
3. Consumers use a 10-second `session.timeout.ms` and start their idle timer only after they receive a partition.
4. The Iceberg catalog uses the JDBC catalog in Postgres, with data files on local disk.

## Why

- Auto-commit can mark messages as done before they are saved, which loses data in a crash. Committing only after saving can cause duplicates instead. Duplicates are harmless when the consumer drops them by ID.
- Kafka reserves a dead consumer's partition until its session times out. Our first test run showed that a short idle timer then quits before reading anything (see [PHASE0_RESULTS.md](../PHASE0_RESULTS.md), section 3).
- The JDBC catalog plus local files needs no extra service, which saves RAM.

## Options not chosen

- **Exactly-once Kafka transactions:** they protect Kafka-to-Kafka steps but not a write to an outside store like our sink or the ledger. ID-based duplicate removal is simpler and covers both.
- **A longer idle timer only:** it hides the problem instead of fixing it.
- **MinIO for local S3:** its community repository is archived.
