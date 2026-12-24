-- =============================================================================
-- 01-phase0.sql - first-start setup for the Phase 0 tests.
--
-- What this file does: creates the Phase 0 test table and the Iceberg catalog database.
-- Why it exists: Phase 0 only checks the plumbing (Postgres -> Debezium -> Kafka,
--   and Spark -> Iceberg). The real ledger tables come in Phase 1 through Flyway.
-- Who runs it: the Postgres container, ONCE, the first time its data volume is empty.
--   To rerun it you must delete the volume (docker compose ... down -v).
-- Safe to change: yes, it is test-only.
-- =============================================================================

-- A separate database where Iceberg's JDBC catalog keeps its table list.
-- Catalog = Iceberg's "phone book": table name -> where its latest metadata file is.
CREATE DATABASE iceberg_catalog;

-- The Phase 0 test table. Every inserted row should appear in Kafka exactly once or more.
CREATE TABLE phase0_events (
    id            BIGSERIAL PRIMARY KEY,                 -- Auto-numbered unique row ID; the consumer uses it to drop duplicates.
    run_id        TEXT        NOT NULL,                  -- Which test run made this row, so old runs never mix with new ones.
    amount_paise  BIGINT      NOT NULL CHECK (amount_paise > 0),  -- CAREFUL: money as whole paise, never decimals.
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()     -- When the row was written (database clock).
);
