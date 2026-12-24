-- =============================================================================
-- V4__network_payments.sql - outward and inward payments, refunds and recovery (Phase 3).
--
-- What this file does:
--   1. Adds payments.counterparty (the outside VPA) and payments.recovery_attempts (backoff).
--   2. Adds shape rules: what an ON_US, OUTWARD and INWARD payment must look like.
--   3. Updates the H8 guard so counterparty can never change either.
--   4. Gives the app login the few extra column rights recovery needs.
-- Why it exists: Phase 3 talks to the UPI switch. A network payment needs an RRN (the
--   network's reference, H5), and recovery needs to remember how often it has checked.
-- Who runs it: Flyway, once, as the database OWNER.
-- CAREFUL: never edit after it has run. Change things in a new migration.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- 1. New columns.
-- ---------------------------------------------------------------------------
-- The person at the OTHER bank: the payee's VPA for outward, the payer's VPA for inward.
-- VPA = Virtual Payment Address, the UPI address like priya@otherbank.
ALTER TABLE payments ADD COLUMN counterparty TEXT
    CONSTRAINT counterparty_length CHECK (counterparty IS NULL OR length(counterparty) BETWEEN 1 AND 100);
-- How many times recovery has checked this PENDING payment. Used for backoff: 1 s, 2 s, 4 s ...
ALTER TABLE payments ADD COLUMN recovery_attempts INT NOT NULL DEFAULT 0
    CONSTRAINT recovery_attempts_not_negative CHECK (recovery_attempts >= 0);

-- ---------------------------------------------------------------------------
-- 2. Shape rules. Each payment type has a fixed shape, so a bug cannot save a half-made payment.
-- ---------------------------------------------------------------------------
-- H5 support: network payments always carry an RRN, on-us payments never do.
ALTER TABLE payments ADD CONSTRAINT rrn_only_for_network CHECK ((type = 'ON_US') = (rrn IS NULL));
-- Outward: money leaves one of OUR accounts to an outside VPA. No Hawk receiver.
ALTER TABLE payments ADD CONSTRAINT outward_shape CHECK (
    type <> 'OUTWARD' OR (from_account IS NOT NULL AND to_account IS NULL AND counterparty IS NOT NULL));
-- Inward: money arrives into one of OUR accounts from outside. No Hawk sender.
ALTER TABLE payments ADD CONSTRAINT inward_shape CHECK (
    type <> 'INWARD' OR (from_account IS NULL AND to_account IS NOT NULL));
-- On-us: no outside person involved.
ALTER TABLE payments ADD CONSTRAINT on_us_has_no_counterparty CHECK (type <> 'ON_US' OR counterparty IS NULL);
-- A refund of an outward payment arrives as a NEW inward payment pointing at the original.
-- (An on-us refund is a new journal on the SAME payment, so it needs no link.)
ALTER TABLE payments ADD CONSTRAINT only_inward_links_original CHECK (original_payment_id IS NULL OR type = 'INWARD');
-- Only PENDING payments are waiting for recovery. A finished payment must not be picked up again.
ALTER TABLE payments ADD CONSTRAINT only_pending_is_checked CHECK (state = 'PENDING' OR next_check_at IS NULL);

-- Recovery looks payments up by RRN (inward retries, refunds). The UNIQUE on rrn (V3) already
-- created an index, so no new index is needed here.

-- ---------------------------------------------------------------------------
-- 3. H8 guard, updated: counterparty joins the facts that can never change.
-- CREATE OR REPLACE swaps the function body; the V3 trigger keeps pointing at it.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION hawk_guard_payment() RETURNS trigger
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
    -- CAREFUL: the facts of a payment never change after creation. Changing the amount,
    -- an account or the outside party would make the journals and the payment disagree.
    IF NEW.type IS DISTINCT FROM OLD.type
       OR NEW.amount_paise IS DISTINCT FROM OLD.amount_paise
       OR NEW.from_account IS DISTINCT FROM OLD.from_account
       OR NEW.to_account IS DISTINCT FROM OLD.to_account
       OR NEW.counterparty IS DISTINCT FROM OLD.counterparty
       OR NEW.original_payment_id IS DISTINCT FROM OLD.original_payment_id
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'H8 violated: payment % facts (type, amount, accounts, counterparty) cannot change', OLD.id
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
    NEW.version := OLD.version + 1;  -- Count every change.
    NEW.updated_at := now();         -- Record when it changed.
    RETURN NEW;
END;
$$;

-- ---------------------------------------------------------------------------
-- 4. App rights. Recovery bumps the attempt counter (next_check_at was granted in V3).
-- The UPDATE right on some payments columns also lets the app take row locks on payments
-- (SELECT ... FOR UPDATE SKIP LOCKED), which recovery uses to claim work.
-- ---------------------------------------------------------------------------
GRANT UPDATE (recovery_attempts) ON payments TO ${ledgerAppUser};
