-- =============================================================================
-- V6__settlement_and_recon.sql - Phase 5: settlement postings, adjustments and the
-- reconciliation engine's own tables (ARCHITECTURE.md sections 4.2, 4.3, 7 and 9).
--
-- What this file does:
--   1. Adds two system accounts: 5100 RECON_LOSS (expense) and 4100 RECON_GAIN (income),
--      so an unexplained difference can finally be written off after investigation.
--   2. settlement_postings: one row per settled cycle. Makes "post settlement" happen once.
--   3. adjustments: one row per correction journal. Makes "adjust" happen once, with a reason.
--   4. Schema "recon": imported settlement files, their lines, recon runs and breaks.
--   5. Login hawk_recon: may READ the ledger but never write it (rule 9.2.1, "read-only"),
--      and may write only inside the recon schema.
-- Why the recon tables live in the ledger database: one Postgres keeps the laptop RAM low.
--   The separate schema and separate login still keep the checker apart from what it checks.
-- Safe to change: add columns or break types. CAREFUL: never give hawk_recon INSERT on
--   public tables. Reconciliation must not be able to change the books it checks.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- 1. Two new system accounts (IDs end in their code, like SystemAccount.java).
-- ---------------------------------------------------------------------------
INSERT INTO accounts (id, code, name, kind, normal_side) VALUES
    ('00000000-0000-0000-0000-000000005100', '5100', 'RECON_LOSS', 'SYSTEM', 'D'),  -- Expense: money we lost and wrote off.
    ('00000000-0000-0000-0000-000000004100', '4100', 'RECON_GAIN', 'SYSTEM', 'C');  -- Income: extra money we could not return.

-- ---------------------------------------------------------------------------
-- 2. Settlement postings: the ledger's record of "cycle N was settled with this journal".
-- ---------------------------------------------------------------------------
CREATE TABLE settlement_postings (
    cycle           INTEGER     PRIMARY KEY,                         -- One posting per cycle, ever. The PK is the idempotency guard.
    file_sha256     TEXT        NOT NULL UNIQUE,                     -- The settlement file it came from. One file settles one cycle.
    journal_id      UUID        NOT NULL UNIQUE REFERENCES journals (id),  -- The SETTLEMENT journal.
    matched_outward BIGINT      NOT NULL CHECK (matched_outward >= 0),  -- Outward money recon matched to our payments.
    matched_inward  BIGINT      NOT NULL CHECK (matched_inward >= 0),   -- Inward money recon matched to our payments.
    file_outward    BIGINT      NOT NULL CHECK (file_outward >= 0),     -- Outward total the network says it settled.
    file_inward     BIGINT      NOT NULL CHECK (file_inward >= 0),      -- Inward total the network says it settled.
    posted_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Matched money is always part of the file's money (matched lines are file lines).
    CONSTRAINT matched_within_file CHECK (matched_outward <= file_outward AND matched_inward <= file_inward)
);

-- ---------------------------------------------------------------------------
-- 3. Adjustments: corrections for breaks. Every fix is a NEW journal (rule 9.2.5).
-- ---------------------------------------------------------------------------
CREATE TABLE adjustments (
    reference     TEXT        PRIMARY KEY CHECK (length(reference) BETWEEN 1 AND 100),  -- Caller's unique id, e.g. "BRK-RRN123-WRITE_OFF". Repeat = same answer.
    rrn           TEXT        CHECK (rrn IS NULL OR length(rrn) BETWEEN 1 AND 40),  -- The break's RRN, if it has one.
    break_type    TEXT        NOT NULL CHECK (length(break_type) BETWEEN 1 AND 40),  -- e.g. UNKNOWN_SETTLEMENT.
    journal_id    UUID        NOT NULL UNIQUE REFERENCES journals (id),  -- The ADJUSTMENT journal.
    debit_code    TEXT        NOT NULL,                              -- System account debited, e.g. '5100'.
    credit_code   TEXT        NOT NULL,                              -- System account credited, e.g. '1900'.
    amount_paise  BIGINT      NOT NULL CHECK (amount_paise > 0),     -- H3.
    reason        TEXT        NOT NULL CHECK (length(reason) BETWEEN 10 AND 500),  -- CAREFUL: a real sentence is required (audit trail).
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- CAREFUL: every adjustment touches suspense. Customer money is never "adjusted" here.
    CONSTRAINT adjustment_uses_suspense CHECK ('1900' IN (debit_code, credit_code)),
    CONSTRAINT adjustment_two_accounts CHECK (debit_code <> credit_code)
);

-- Both tables are history: never edited, never deleted (same rule as journals, H2).
CREATE TRIGGER settlement_postings_append_only BEFORE UPDATE OR DELETE ON settlement_postings
    FOR EACH ROW EXECUTE FUNCTION hawk_reject_change();
CREATE TRIGGER settlement_postings_no_truncate BEFORE TRUNCATE ON settlement_postings
    FOR EACH STATEMENT EXECUTE FUNCTION hawk_reject_change();
CREATE TRIGGER adjustments_append_only BEFORE UPDATE OR DELETE ON adjustments
    FOR EACH ROW EXECUTE FUNCTION hawk_reject_change();
CREATE TRIGGER adjustments_no_truncate BEFORE TRUNCATE ON adjustments
    FOR EACH STATEMENT EXECUTE FUNCTION hawk_reject_change();

-- The ledger app writes these two tables (from SettlementService and AdjustmentService).
GRANT SELECT, INSERT ON settlement_postings, adjustments TO ${ledgerAppUser};

-- ---------------------------------------------------------------------------
-- 4. The reconciliation engine's own tables.
-- ---------------------------------------------------------------------------
CREATE SCHEMA recon;

-- One row per accepted settlement file. The SHA-256 fingerprint blocks double imports (rule 9.2.2).
CREATE TABLE recon.settlement_files (
    sha256        TEXT        PRIMARY KEY,                     -- Fingerprint of the exact file bytes.
    cycle         INTEGER     NOT NULL UNIQUE,                 -- Which cycle it settles. A second, DIFFERENT file for the same cycle is refused.
    file_name     TEXT        NOT NULL,                        -- Name it arrived with, for people.
    cutoff        TIMESTAMPTZ NOT NULL,                        -- Network time the cycle closed. Payments before it belong to this cycle or earlier.
    row_count     INTEGER     NOT NULL CHECK (row_count >= 0), -- Control total: lines.
    sum_paise     BIGINT      NOT NULL CHECK (sum_paise >= 0), -- Control total: money.
    imported_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per line in a settlement file.
CREATE TABLE recon.settlement_items (
    sha256        TEXT        NOT NULL REFERENCES recon.settlement_files (sha256),
    line_no       INTEGER     NOT NULL,                        -- Position in the file (a duplicate RRN still gets its own line).
    cycle         INTEGER     NOT NULL,                        -- Copied from the file, for quick queries.
    rrn           TEXT        NOT NULL,                        -- Network reference used for matching.
    direction     TEXT        NOT NULL CHECK (direction IN ('OUTWARD', 'INWARD')),
    amount_paise  BIGINT      NOT NULL CHECK (amount_paise > 0),
    PRIMARY KEY (sha256, line_no)
);
CREATE INDEX settlement_items_rrn_idx ON recon.settlement_items (rrn);

-- One row per reconciliation run. A run replaces nothing: it is a log of what was checked.
CREATE TABLE recon.runs (
    id            BIGSERIAL   PRIMARY KEY,
    up_to_cycle   INTEGER     NOT NULL,                        -- Latest settlement cycle known to this run.
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ,                                 -- NULL = the run never finished (crashed). Rule: just run again.
    summary       JSONB                                        -- Counts per result, e.g. {"MATCHED": 950, "TIMING": 3}.
);

-- One row per open or closed break, keyed by RRN. Its state moves through rule 9.2.4.
CREATE TABLE recon.breaks (
    rrn            TEXT        PRIMARY KEY,                    -- One break per RRN (its type may change as more data arrives).
    break_type     TEXT        NOT NULL CHECK (break_type IN (
                       'TIMING', 'MISSING_IN_SETTLEMENT', 'MISSING_IN_NETWORK', 'MISSING_IN_LEDGER',
                       'UNKNOWN_SETTLEMENT', 'AMOUNT_MISMATCH', 'STATUS_MISMATCH', 'DUPLICATE')),
    state          TEXT        NOT NULL CHECK (state IN ('OPEN', 'AUTO_CLEARED', 'ADJUSTED', 'WRITTEN_OFF')),
    first_seen_run BIGINT      NOT NULL REFERENCES recon.runs (id),  -- When we first noticed it.
    last_seen_run  BIGINT      NOT NULL REFERENCES recon.runs (id),  -- When we last saw it still wrong.
    opened_at      TIMESTAMPTZ NOT NULL DEFAULT now(),         -- Ageing starts here (rule 9.2.6).
    closed_at      TIMESTAMPTZ,                                -- Set when it leaves OPEN.
    detail         TEXT        NOT NULL,                       -- Plain words: what each source said.
    adjustment_ref TEXT,                                       -- The adjustments.reference that fixed it, if any.
    CONSTRAINT closed_has_time CHECK ((state = 'OPEN') = (closed_at IS NULL))
);

-- ---------------------------------------------------------------------------
-- 5. The recon login: read the ledger, write only its own schema.
-- ---------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${reconUser}') THEN
        CREATE ROLE ${reconUser} LOGIN PASSWORD '${reconPassword}';  -- No special powers (the defaults).
    END IF;
    -- GRANT CONNECT needs the database name, which differs between the stack and tests.
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO ${reconUser}', current_database());
END
$$;

GRANT USAGE ON SCHEMA public TO ${reconUser};
-- CAREFUL: SELECT only. Rule 9.2.1: reconciliation never changes the ledger.
GRANT SELECT ON accounts, payments, journals, ledger_entries, settlement_postings, adjustments TO ${reconUser};

GRANT USAGE ON SCHEMA recon TO ${reconUser};
GRANT SELECT, INSERT ON recon.settlement_files, recon.settlement_items TO ${reconUser};  -- Files are never edited.
GRANT SELECT, INSERT, UPDATE ON recon.runs, recon.breaks TO ${reconUser};              -- Runs finish; breaks change state.
GRANT USAGE ON SEQUENCE recon.runs_id_seq TO ${reconUser};                             -- Needed for BIGSERIAL ids.
-- Imported files are evidence: nobody may edit or delete them, not even the owner by accident.
CREATE TRIGGER settlement_files_append_only BEFORE UPDATE OR DELETE ON recon.settlement_files
    FOR EACH ROW EXECUTE FUNCTION hawk_reject_change();
CREATE TRIGGER settlement_items_append_only BEFORE UPDATE OR DELETE ON recon.settlement_items
    FOR EACH ROW EXECUTE FUNCTION hawk_reject_change();
