-- =============================================================================
-- V9__risk_alerts.sql - Phase 12: where the risk worker writes its alerts.
--
-- What this file does:
--   1. Schema "risk": alerts (one per account per India day) and worker (one row: is it alive, how far behind).
--   2. Login hawk_risk: may READ account ids and kinds, may write only inside the risk schema.
-- CAREFUL: never give hawk_risk UPDATE on public tables. To block an account it must ask the ledger
--   (POST /internal/risk/debit-block), so the books are changed only by the ledger's own code.
-- Safe to change: add columns to risk.alerts. Never edit this file after it has run; add a V10 instead.
-- =============================================================================
CREATE SCHEMA risk;

CREATE TABLE risk.alerts (
    account_id  UUID             NOT NULL REFERENCES accounts (id),
    day         DATE             NOT NULL,                    -- India business day of the payment.
    payment_id  UUID             NOT NULL REFERENCES payments (id),  -- The payment that crossed the alarm level.
    payment_at  TIMESTAMPTZ      NOT NULL,                    -- When that payment happened...
    created_at  TIMESTAMPTZ      NOT NULL DEFAULT now(),      -- ...and when we noticed. The difference = time to detect.
    score       DOUBLE PRECISION NOT NULL,
    reasons     TEXT[]           NOT NULL,                    -- Top 3, in plain words.
    blocked_at  TIMESTAMPTZ,                                  -- When the ledger confirmed the debit block.
    cleared_at  TIMESTAMPTZ,                                  -- When a person said "this customer is fine".
    PRIMARY KEY (account_id, day)                             -- Reading Kafka again can never create a second alert.
);

CREATE TABLE risk.worker (
    one       BOOLEAN     PRIMARY KEY DEFAULT TRUE CHECK (one),  -- Only one row can exist.
    beat_at   TIMESTAMPTZ,                                       -- Last sign of life.
    scored    BIGINT      NOT NULL DEFAULT 0,                    -- Payments scored since it started.
    behind    BIGINT      NOT NULL DEFAULT 0                     -- Kafka messages still waiting.
);
INSERT INTO risk.worker DEFAULT VALUES;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${riskUser}') THEN
        CREATE ROLE ${riskUser} LOGIN PASSWORD '${riskPassword}';
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO ${riskUser}', current_database());
END
$$;

GRANT USAGE ON SCHEMA risk, public TO ${riskUser};
GRANT SELECT (id, kind, created_at) ON accounts TO ${riskUser};     -- No names: the risk engine does not need them.
GRANT SELECT, INSERT, UPDATE ON risk.alerts TO ${riskUser};         -- No DELETE: an alert is history.
GRANT SELECT, UPDATE ON risk.worker TO ${riskUser};

GRANT USAGE ON SCHEMA risk TO ${auditUser};                         -- The Control Room and hawk prove read with this login.
GRANT SELECT ON ALL TABLES IN SCHEMA risk TO ${auditUser};
