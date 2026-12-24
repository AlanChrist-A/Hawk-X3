-- =============================================================================
-- V8__event_currency.sql - Phase 8: the first schema change to Hawk's events ("add a schema field").
--
-- What this file does: both outbox events gain ONE new optional field, "currency": "INR" (the
--   ISO 4217 code of amount_paise). The two trigger functions from V5 are replaced with copies that
--   are identical except for that one line each.
-- Why "currency": Hawk only moves Indian rupees today, but every real money event should say which
--   money it is. It is also the smallest honest change to show SAFE SCHEMA EVOLUTION:
--     - the contract (schemas/events/*.json) lists it as OPTIONAL, so every event written before V8
--       (no currency) stays valid. tests/lake/test_schema_compat.py enforces "only add optional fields";
--     - Kafka, bronze and both validators accept old and new events side by side;
--     - silver adds a currency column when the first event carrying it arrives (Iceberg ALTER TABLE
--       ADD COLUMN, no data file rewritten); older rows read it as NULL.
-- How it reaches a running bank: Break the Bank starts the ledger at V7 (spring.flyway.target=7), sends
--   traffic, then restarts the ledger without the target, so Flyway applies V8 mid-run, as a real
--   deployment would (scenario add_schema_field in src/hawk/chaos/scenarios.py).
-- CAREFUL: CREATE OR REPLACE keeps the owner, SECURITY DEFINER and the REVOKEs from V5 as they are.
--   Never rename or remove a payload field here: that needs a v2 contract and a v2 topic.
-- =============================================================================

CREATE OR REPLACE FUNCTION hawk_outbox_entry() RETURNS trigger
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
        -- Same key rule as V5: the account for customers and merchants, the journal for system accounts.
        CASE WHEN NEW.account_seq IS NULL THEN NEW.journal_id::text ELSE NEW.account_id::text END,
        'ledger.entry.posted',
        jsonb_build_object(
            'event_id',       event_id,
            'event_type',     'ledger.entry.posted',
            'schema_version', 1,                          -- Still v1: adding an optional field is not a new version.
            'occurred_at',    NEW.posted_at,
            'payment_id',     pay_id,
            'journal_id',     NEW.journal_id,
            'journal_kind',   j_kind,
            'entry_id',       NEW.id,
            'account_id',     NEW.account_id,             -- IDs only: never names or phone numbers.
            'account_seq',    NEW.account_seq,
            'side',           NEW.side,
            'amount_paise',   NEW.amount_paise,
            'balance_after',  NEW.balance_after,
            'trace_id',       NULL,                       -- Filled in when tracing arrives (Phase 13).
            'currency',       'INR'                       -- NEW in V8. CHANGE ME only together with the contract's enum.
        )
    );
    RETURN NULL;  -- AFTER triggers ignore the return value.
END;
$$;

CREATE OR REPLACE FUNCTION hawk_outbox_payment() RETURNS trigger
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
            'trace_id',            NULL,
            'currency',            'INR'                  -- NEW in V8.
        )
    );
    RETURN NULL;
END;
$$;
