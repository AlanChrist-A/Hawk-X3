-- =============================================================================
-- V3__payments_and_app_role.sql - payments, idempotency, state history, and the app's own login.
--
-- What this file does:
--   1. Creates payments (H5: one RRN at most once), payment_transitions (append-only
--      state history) and idempotency_keys (H4: one key = at most one payment).
--   2. Links journals to payments with a foreign key (left open in Phase 1).
--   3. Adds the H8 guard: only the allowed state moves, and payment facts never change.
--   4. Creates hawk_ledger, a LOGIN that owns nothing and gets only the rights the app
--      needs (closes the Phase 1 gap where a table owner could disable triggers).
-- Who runs it: Flyway, once, as the database OWNER.
-- Placeholders: ${ledgerAppUser} and ${ledgerAppPassword} are filled in by Flyway from
--   application.yaml (spring.flyway.placeholders), so no password is written in this file.
-- CAREFUL: never edit after it has run. Change things in a new migration.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- payments: one row per payment attempt.
-- ---------------------------------------------------------------------------
CREATE TABLE payments (
    id                  UUID        PRIMARY KEY,                 -- Unique payment ID.
    rrn                 TEXT        UNIQUE,                      -- H5: network reference (outward/inward, Phase 3); unique index.
    type                TEXT        NOT NULL
                        CONSTRAINT payment_type_valid CHECK (type IN ('ON_US', 'OUTWARD', 'INWARD')),
    original_payment_id UUID        REFERENCES payments (id),    -- Set when this payment refunds another one.
    from_account        UUID        REFERENCES accounts (id),    -- Sender (NULL for inward: the sender is at another bank).
    to_account          UUID        REFERENCES accounts (id),    -- Receiver (NULL for outward).
    amount_paise        BIGINT      NOT NULL
                        CONSTRAINT payment_amount_positive CHECK (amount_paise > 0),  -- H3.
    state               TEXT        NOT NULL
                        CONSTRAINT payment_state_valid CHECK (state IN ('PENDING', 'POSTED', 'FAILED', 'REVERSED', 'REFUNDED')),
    failure_reason      TEXT,                                    -- Why it FAILED, e.g. INSUFFICIENT_FUNDS.
    next_check_at       TIMESTAMPTZ,                             -- When recovery should look at a PENDING payment (Phase 3).
    version             INT         NOT NULL DEFAULT 0,          -- Bumped on every update by the trigger below.
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT failed_needs_reason CHECK (state <> 'FAILED' OR failure_reason IS NOT NULL),
    -- An on-us payment moves money between two DIFFERENT accounts of our bank.
    CONSTRAINT on_us_has_both_accounts CHECK (
        type <> 'ON_US' OR (from_account IS NOT NULL AND to_account IS NOT NULL AND from_account <> to_account))
);

-- Recovery (Phase 3) will look for PENDING payments that are due for a check. A partial index stays small.
CREATE INDEX payments_pending_due_idx ON payments (next_check_at) WHERE state = 'PENDING';

-- ---------------------------------------------------------------------------
-- payment_transitions: every state change, kept forever (append-only).
-- ---------------------------------------------------------------------------
CREATE TABLE payment_transitions (
    id          UUID        PRIMARY KEY,                         -- Unique ID of this history row.
    payment_id  UUID        NOT NULL REFERENCES payments (id),   -- Which payment changed.
    from_state  TEXT,                                            -- Old state; NULL when the payment was created.
    to_state    TEXT        NOT NULL,                            -- New state.
    reason      TEXT        NOT NULL,                            -- Why, in plain words.
    at          TIMESTAMPTZ NOT NULL DEFAULT now()               -- When.
);
CREATE INDEX payment_transitions_payment_idx ON payment_transitions (payment_id);

-- ---------------------------------------------------------------------------
-- idempotency_keys: remembers each Idempotency-Key and the response we gave (ARCHITECTURE.md 5.6).
-- ---------------------------------------------------------------------------
CREATE TABLE idempotency_keys (
    key              TEXT        PRIMARY KEY                     -- H4: the primary key lets only ONE request claim a key.
                     CONSTRAINT idempotency_key_length CHECK (length(key) BETWEEN 1 AND 200),
    request_hash     TEXT        NOT NULL,                       -- SHA-256 of the request body, to spot "same key, different body".
    payment_id       UUID        REFERENCES payments (id),       -- The payment this key created.
    response_status  INT,                                        -- HTTP status we returned. NULL = still in progress.
    response_body    JSONB,                                      -- The exact response we returned, replayed on retries.
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at     TIMESTAMPTZ                                 -- When the response was saved.
);

-- Phase 1 left this open: every journal with a payment_id must point to a real payment.
ALTER TABLE journals ADD CONSTRAINT journals_payment_fk FOREIGN KEY (payment_id) REFERENCES payments (id);

-- ---------------------------------------------------------------------------
-- H2 for the new history tables: no edits, no deletes, no emptying.
-- (hawk_reject_change() comes from V2.)
-- ---------------------------------------------------------------------------
CREATE TRIGGER payment_transitions_append_only BEFORE UPDATE OR DELETE ON payment_transitions
    FOR EACH ROW EXECUTE FUNCTION hawk_reject_change();
CREATE TRIGGER payment_transitions_no_truncate BEFORE TRUNCATE ON payment_transitions
    FOR EACH STATEMENT EXECUTE FUNCTION hawk_reject_change();
CREATE TRIGGER payments_no_delete BEFORE DELETE ON payments
    FOR EACH ROW EXECUTE FUNCTION hawk_reject_change();
CREATE TRIGGER payments_no_truncate BEFORE TRUNCATE ON payments
    FOR EACH STATEMENT EXECUTE FUNCTION hawk_reject_change();

-- ---------------------------------------------------------------------------
-- H8: the payment state machine, enforced in the database (mirrors PaymentState.java).
-- ---------------------------------------------------------------------------
CREATE FUNCTION hawk_guard_payment() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        -- A brand-new payment can only start in one of these three states.
        IF NEW.state NOT IN ('PENDING', 'POSTED', 'FAILED') THEN
            RAISE EXCEPTION 'H8 violated: a new payment cannot start as %', NEW.state USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    -- UPDATE from here on.
    -- CAREFUL: the facts of a payment never change after creation. Changing the amount
    -- or an account would make the journals and the payment disagree.
    IF NEW.type IS DISTINCT FROM OLD.type
       OR NEW.amount_paise IS DISTINCT FROM OLD.amount_paise
       OR NEW.from_account IS DISTINCT FROM OLD.from_account
       OR NEW.to_account IS DISTINCT FROM OLD.to_account
       OR NEW.original_payment_id IS DISTINCT FROM OLD.original_payment_id
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'H8 violated: payment % facts (type, amount, accounts) cannot change', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    -- The network reference can be set once (NULL -> value), never changed afterwards.
    IF OLD.rrn IS NOT NULL AND NEW.rrn IS DISTINCT FROM OLD.rrn THEN
        RAISE EXCEPTION 'H8 violated: payment % RRN cannot change once set', OLD.id USING ERRCODE = 'restrict_violation';
    END IF;
    -- Only these state moves are allowed (ARCHITECTURE.md 5.4). Staying in the same state is fine.
    IF NEW.state <> OLD.state AND (OLD.state, NEW.state) NOT IN (
           ('PENDING', 'POSTED'), ('PENDING', 'REVERSED'), ('POSTED', 'REFUNDED')) THEN
        RAISE EXCEPTION 'H8 violated: payment % cannot move from % to %', OLD.id, OLD.state, NEW.state
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.version := OLD.version + 1;  -- Count every change (useful for optimistic checks later).
    NEW.updated_at := now();         -- Record when it changed.
    RETURN NEW;
END;
$$;

CREATE TRIGGER payments_guard BEFORE INSERT OR UPDATE ON payments
    FOR EACH ROW EXECUTE FUNCTION hawk_guard_payment();

-- ---------------------------------------------------------------------------
-- The app's own login: least privilege.
-- ---------------------------------------------------------------------------
-- Roles belong to the whole Postgres server, not one database, so create it only if missing.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${ledgerAppUser}') THEN
        -- LOGIN = may connect. NOSUPERUSER etc. are the defaults: no special powers.
        CREATE ROLE ${ledgerAppUser} LOGIN PASSWORD '${ledgerAppPassword}';
    END IF;
END
$$;

-- The app may find tables in the schema, but (since Postgres 15) cannot CREATE anything there.
GRANT USAGE ON SCHEMA public TO ${ledgerAppUser};

-- Read and add rows. CAREFUL: no DELETE and no TRUNCATE anywhere, so history cannot be removed.
GRANT SELECT, INSERT ON accounts, account_balances, journals, ledger_entries,
                        payments, payment_transitions, idempotency_keys TO ${ledgerAppUser};

-- Column-level UPDATE rights: only the columns the app legitimately changes.
GRANT UPDATE (status) ON accounts TO ${ledgerAppUser};                       -- Block or close an account.
GRANT UPDATE (state, failure_reason, rrn, next_check_at) ON payments TO ${ledgerAppUser};  -- State moves (H8 still checks them).
GRANT UPDATE (payment_id, response_status, response_body, completed_at) ON idempotency_keys TO ${ledgerAppUser};  -- Save the response.
-- CAREFUL: no UPDATE on account_balances, ledger_entries or journals at all.

-- ---------------------------------------------------------------------------
-- Deadlock-free locking, as a function the app may call.
-- Why a function: Postgres requires UPDATE rights to lock rows with SELECT ... FOR UPDATE,
-- and the app deliberately has NO update rights on account_balances (found in our first
-- Phase 2 test run: "permission denied for table account_balances"). This function runs
-- with its owner's rights (SECURITY DEFINER), so the app can lock rows without being able
-- to change them. It also puts the lock ORDER inside the database, where nobody can forget it.
-- ---------------------------------------------------------------------------
CREATE FUNCTION hawk_lock_accounts(first_id UUID, second_id UUID)
RETURNS TABLE (id UUID, status TEXT, balance_paise BIGINT)
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    -- CAREFUL: ORDER BY before FOR UPDATE = rows are locked in ascending id order. If A pays B
    -- while B pays A, both lock the smaller id first, so one waits instead of a deadlock.
    -- The locks last until the CALLER's transaction commits or rolls back.
    SELECT a.id, a.status, b.balance_paise
    FROM account_balances b JOIN accounts a ON a.id = b.account_id
    WHERE b.account_id IN (first_id, second_id)
    ORDER BY b.account_id
    FOR UPDATE OF b
$$;
REVOKE ALL ON FUNCTION hawk_lock_accounts(UUID, UUID) FROM PUBLIC;                  -- Nobody by default...
GRANT EXECUTE ON FUNCTION hawk_lock_accounts(UUID, UUID) TO ${ledgerAppUser};      -- ...except the app.

-- The entry trigger must update account_balances, which the app may not touch.
-- SECURITY DEFINER = the function runs with its OWNER's rights, not the caller's.
-- A fixed search_path stops a caller from tricking it into using look-alike tables.
ALTER FUNCTION hawk_apply_entry() SECURITY DEFINER SET search_path = public, pg_temp;
