-- =============================================================================
-- V5__outbox_events.sql - the transactional outbox (Phase 4, guarantee H9).
--
-- What this file does:
--   1. Creates the OUTBOX table: one row per business event, in Debezium's column names.
--   2. Adds TRIGGERS so Postgres itself writes the event rows, inside the SAME transaction
--      as the money change:
--        - every new ledger entry       -> one 'ledger.entry.posted' event (topic hawk.ledger.entries.v1)
--        - every new payment / new state -> one 'payment.state.changed' event (topic hawk.ledger.payments.v1)
--   3. Makes the outbox append-only (nobody may edit or delete an event).
--   4. Creates the CDC login (hawk_cdc) and the publication Debezium reads.
-- Why triggers (your Phase 4 choice): no Java code path can forget an event. If the money
--   commits, its event commits; if it rolls back, the event rolls back too. That is H9:
--   "every ledger change has its event, and no event exists without its change".
-- Who uses it: Flyway runs it at ledger start-up as the owner. Debezium reads the outbox
--   through the publication below (connect/hawk-outbox-connector.json).
-- Safe to change: the CHANGE ME values. Never change a column name: Debezium's
--   Outbox Event Router looks for exactly these names.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- 1. A time-sorted unique ID (UUID version 7) for every event.
-- Postgres 16 has no built-in uuidv7(), so we build one: the first 48 bits are the time
-- in milliseconds, the rest are random. Sorting the IDs sorts the events by creation time.
-- ---------------------------------------------------------------------------
CREATE FUNCTION hawk_uuid_v7() RETURNS uuid
LANGUAGE sql VOLATILE AS $$
    SELECT encode(
        set_bit(set_bit(                                   -- Bits 52 and 53 turn version 4 (0100) into version 7 (0111).
            overlay(uuid_send(gen_random_uuid())           -- Start from 16 random bytes (a version 4 UUID)...
                    placing substring(int8send(floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint) FROM 3)
                    FROM 1 FOR 6),                         -- ...and put the 6-byte millisecond time at the front.
            52, 1), 53, 1),
        'hex')::uuid;                                      -- Back from bytes to a UUID.
$$;

-- ---------------------------------------------------------------------------
-- 2. The outbox table. Column names follow Debezium's Outbox Event Router defaults.
-- ---------------------------------------------------------------------------
CREATE TABLE outbox (
    id             UUID        PRIMARY KEY DEFAULT hawk_uuid_v7(),  -- The event_id. Debezium sends it as the "id" header.
    aggregatetype  TEXT        NOT NULL                              -- Chooses the Kafka topic: hawk.ledger.<this>.v1
                   CONSTRAINT outbox_known_topic CHECK (aggregatetype IN ('payments', 'entries')),
    aggregateid    TEXT        NOT NULL,                             -- Becomes the Kafka KEY, so one key = one partition = kept in order.
    type           TEXT        NOT NULL,                             -- Event type, e.g. ledger.entry.posted.
    payload        JSONB       NOT NULL,                             -- The event body (schemas/events/*.json).
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()                -- When the money transaction ran.
);
CREATE INDEX outbox_created_idx ON outbox (created_at);              -- For "events since ..." checks.

-- Append-only, like the ledger itself (H2). Cleanup of old rows comes later and only after
-- `hawk prove` confirms they reached Kafka (ARCHITECTURE.md section 6); it will replace this guard.
CREATE TRIGGER outbox_append_only BEFORE UPDATE OR DELETE ON outbox
    FOR EACH ROW EXECUTE FUNCTION hawk_reject_change();
CREATE TRIGGER outbox_no_truncate BEFORE TRUNCATE ON outbox
    FOR EACH STATEMENT EXECUTE FUNCTION hawk_reject_change();

-- ---------------------------------------------------------------------------
-- 3. Event for every ledger entry.
-- Runs AFTER INSERT, so account_seq and balance_after (set by the V2 BEFORE trigger) are known.
-- CAREFUL: SECURITY DEFINER = runs with the OWNER's rights. The app login has NO rights on
-- the outbox at all, so the app can never forge, edit or skip an event by itself.
-- ---------------------------------------------------------------------------
CREATE FUNCTION hawk_outbox_entry() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    pay_id   UUID;   -- The payment this entry belongs to (NULL for deposits).
    j_kind   TEXT;   -- Journal recipe name, e.g. ON_US.
    event_id UUID := hawk_uuid_v7();
BEGIN
    SELECT payment_id, kind INTO pay_id, j_kind FROM journals WHERE id = NEW.journal_id;
    INSERT INTO outbox (id, aggregatetype, aggregateid, type, payload)
    VALUES (
        event_id,
        'entries',
        -- Key: the account for customer and merchant accounts, so all of one account's events
        -- land in ONE partition in account_seq order. System accounts have no account_seq and
        -- would make one giant hot key, so they use the journal ID instead (ARCHITECTURE.md 8.1).
        CASE WHEN NEW.account_seq IS NULL THEN NEW.journal_id::text ELSE NEW.account_id::text END,
        'ledger.entry.posted',
        jsonb_build_object(
            'event_id',       event_id,
            'event_type',     'ledger.entry.posted',
            'schema_version', 1,                          -- CHANGE ME only with a new schema file.
            'occurred_at',    NEW.posted_at,
            'payment_id',     pay_id,
            'journal_id',     NEW.journal_id,
            'journal_kind',   j_kind,
            'entry_id',       NEW.id,
            'account_id',     NEW.account_id,             -- IDs only: never names or phone numbers.
            'account_seq',    NEW.account_seq,            -- 1, 2, 3 ... per account; consumers check for gaps.
            'side',           NEW.side,
            'amount_paise',   NEW.amount_paise,
            'balance_after',  NEW.balance_after,
            'trace_id',       NULL                        -- Filled in when tracing arrives (Phase 13).
        )
    );
    RETURN NULL;  -- AFTER triggers ignore the return value.
END;
$$;

CREATE TRIGGER ledger_entries_outbox AFTER INSERT ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION hawk_outbox_entry();

-- ---------------------------------------------------------------------------
-- 4. Event for every new payment and every state move.
-- `version` (bumped by the H8 guard) tells consumers the order of one payment's events.
-- ---------------------------------------------------------------------------
CREATE FUNCTION hawk_outbox_payment() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    event_id UUID := hawk_uuid_v7();
BEGIN
    INSERT INTO outbox (id, aggregatetype, aggregateid, type, payload)
    VALUES (
        event_id,
        'payments',
        NEW.id::text,                                     -- Key: the payment, so its events stay in order.
        'payment.state.changed',
        jsonb_build_object(
            'event_id',            event_id,
            'event_type',          'payment.state.changed',
            'schema_version',      1,
            'occurred_at',         NEW.updated_at,
            'payment_id',          NEW.id,
            'payment_type',        NEW.type,
            'from_state',          CASE WHEN TG_OP = 'INSERT' THEN NULL ELSE OLD.state END,
            'to_state',            NEW.state,
            'version',             NEW.version,
            'amount_paise',        NEW.amount_paise,
            'from_account',        NEW.from_account,
            'to_account',          NEW.to_account,
            'rrn',                 NEW.rrn,
            'failure_reason',      NEW.failure_reason,
            'original_payment_id', NEW.original_payment_id,
            'trace_id',            NULL
        )
    );
    RETURN NULL;
END;
$$;

CREATE TRIGGER payments_outbox_insert AFTER INSERT ON payments
    FOR EACH ROW EXECUTE FUNCTION hawk_outbox_payment();
-- Only real state moves make an event; bumping recovery_attempts or next_check_at does not.
CREATE TRIGGER payments_outbox_state AFTER UPDATE OF state ON payments
    FOR EACH ROW WHEN (OLD.state IS DISTINCT FROM NEW.state)
    EXECUTE FUNCTION hawk_outbox_payment();

-- Only the owner may run these functions directly (triggers still fire for everyone).
REVOKE ALL ON FUNCTION hawk_outbox_entry() FROM PUBLIC;
REVOKE ALL ON FUNCTION hawk_outbox_payment() FROM PUBLIC;

-- ---------------------------------------------------------------------------
-- 5. The CDC login for Debezium: may stream the WAL and read the outbox, nothing else.
-- Roles belong to the whole server, so create it only if missing (same pattern as V3).
-- ---------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${cdcUser}') THEN
        -- REPLICATION = allowed to stream the WAL. CAREFUL: password comes from a Flyway placeholder.
        CREATE ROLE ${cdcUser} LOGIN REPLICATION PASSWORD '${cdcPassword}';
    END IF;
    -- The database name differs in tests, so look it up instead of writing "ledger".
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO ${cdcUser}', current_database());
END
$$;
GRANT USAGE ON SCHEMA public TO ${cdcUser};
GRANT SELECT ON outbox TO ${cdcUser};          -- Needed for Debezium's first snapshot. No other table.

-- The publication = the list of tables whose changes go out through logical replication.
-- Created here (not by Debezium) so the CDC login does not need to own any table.
CREATE PUBLICATION hawk_outbox_pub FOR TABLE outbox;
