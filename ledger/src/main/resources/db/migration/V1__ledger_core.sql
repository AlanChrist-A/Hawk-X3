-- =============================================================================
-- V1__ledger_core.sql - the ledger tables and the bank's own system accounts.
--
-- What this file does: creates accounts, account_balances, journals and ledger_entries,
--   with CHECK constraints for the simple rules, and inserts the 4 system accounts.
-- Why it exists: this is the bank's record book. Every rupee lives here as whole paise.
-- Who runs it: Flyway, exactly once per database, on app or test startup.
--   CAREFUL: never edit this file after it has run anywhere. Flyway stores a checksum
--   and will refuse to start. Make changes in a NEW file (V3__..., V4__...).
-- What comes next: V2__ledger_guards.sql adds the triggers that make H1, H2, H6 and H7
--   impossible to break, even with direct SQL.
-- Not here yet: payments, idempotency keys and the outbox arrive in Phase 2.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- accounts: one row per account, for customers, merchants and the bank itself.
-- ---------------------------------------------------------------------------
CREATE TABLE accounts (
    id           UUID        PRIMARY KEY,                     -- Unique random ID (fixed IDs for system accounts).
    code         TEXT        UNIQUE,                          -- Chart-of-accounts number such as '2200'; system accounts only.
    name         TEXT        NOT NULL,                        -- Human-readable label; fake names only, never real people.
    kind         TEXT        NOT NULL
                 CONSTRAINT account_kind_valid CHECK (kind IN ('CUSTOMER', 'MERCHANT', 'SYSTEM')),
    -- Normal side = the side that INCREASES the balance. D for assets, C for liabilities.
    normal_side  CHAR(1)     NOT NULL
                 CONSTRAINT account_normal_side_valid CHECK (normal_side IN ('D', 'C')),
    -- DEBIT_BLOCKED = money can arrive but not leave (used by the risk engine later, and reversible).
    status       TEXT        NOT NULL DEFAULT 'ACTIVE'
                 CONSTRAINT account_status_valid CHECK (status IN ('ACTIVE', 'DEBIT_BLOCKED', 'CLOSED')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),          -- When the account was opened (database clock).
    -- System accounts must have a code; customer and merchant accounts must not.
    CONSTRAINT account_code_only_for_system CHECK ((kind = 'SYSTEM') = (code IS NOT NULL)),
    -- CAREFUL: customer and merchant money is a liability (the bank owes it), so credits increase it.
    -- A customer marked 'D' would flip every balance the wrong way.
    CONSTRAINT customer_money_is_liability CHECK (kind = 'SYSTEM' OR normal_side = 'C')
);

-- ---------------------------------------------------------------------------
-- account_balances: a running balance for customer and merchant accounts ONLY.
-- System accounts (like 2200) are touched by almost every payment. Locking one row for
-- them would make all payments queue behind each other (the "hot account" problem), so
-- their balance is calculated from entries instead.
-- ---------------------------------------------------------------------------
CREATE TABLE account_balances (
    account_id     UUID   PRIMARY KEY REFERENCES accounts (id),  -- One balance row per account.
    -- CAREFUL: H6, a customer or merchant can never owe the bank money (no overdraft).
    balance_paise  BIGINT NOT NULL DEFAULT 0
                   CONSTRAINT balance_never_negative CHECK (balance_paise >= 0),
    last_seq       BIGINT NOT NULL DEFAULT 0                    -- Sequence number of this account's latest entry.
);

-- ---------------------------------------------------------------------------
-- journals: one row per business event (a deposit, a payment step, a reversal ...).
-- ---------------------------------------------------------------------------
CREATE TABLE journals (
    id          UUID        PRIMARY KEY,                      -- Unique ID of this journal.
    payment_id  UUID,                                         -- Which payment it belongs to; the FK is added in Phase 2. NULL for deposits.
    kind        TEXT        NOT NULL,                         -- Recipe name, e.g. ON_US or OUTWARD_REVERSAL (see JournalRecipe.java).
    posted_at   TIMESTAMPTZ NOT NULL DEFAULT now(),           -- When it was written.
    -- The same step of the same payment can never be posted twice (e.g. two reversals).
    CONSTRAINT one_journal_per_payment_step UNIQUE (payment_id, kind)
);

-- ---------------------------------------------------------------------------
-- ledger_entries: the individual debit and credit lines. Append-only (see V2).
-- ---------------------------------------------------------------------------
CREATE TABLE ledger_entries (
    id             UUID        PRIMARY KEY,                   -- Unique ID of this line.
    journal_id     UUID        NOT NULL REFERENCES journals (id),  -- The journal this line belongs to.
    account_id     UUID        NOT NULL REFERENCES accounts (id),  -- The account it changes.
    side           CHAR(1)     NOT NULL
                   CONSTRAINT entry_side_valid CHECK (side IN ('D', 'C')),
    -- CAREFUL: H3, whole paise and always above zero. The side shows direction, never a minus sign.
    amount_paise   BIGINT      NOT NULL
                   CONSTRAINT amount_positive CHECK (amount_paise > 0),
    account_seq    BIGINT,                                    -- 1, 2, 3 ... per customer/merchant account, set by the V2 trigger. NULL for system accounts.
    balance_after  BIGINT,                                    -- The account's balance right after this line, set by the V2 trigger.
    posted_at      TIMESTAMPTZ NOT NULL DEFAULT now(),        -- When it was written.
    -- Two lines can never share a sequence number on the same account (a gap-free, ordered statement).
    CONSTRAINT one_entry_per_account_seq UNIQUE (account_id, account_seq)
);

-- Index = a lookup shortcut. The H1 check sums one journal's lines at every commit, so it must be fast.
CREATE INDEX ledger_entries_journal_idx ON ledger_entries (journal_id);

-- ---------------------------------------------------------------------------
-- The bank's own accounts (chart of accounts, ARCHITECTURE.md 4.2).
-- IDs must match SystemAccount.java exactly.
-- ---------------------------------------------------------------------------
INSERT INTO accounts (id, code, name, kind, normal_side) VALUES
    ('00000000-0000-0000-0000-000000001000', '1000', 'RBI_SETTLEMENT',        'SYSTEM', 'D'),  -- Asset: our money at the central bank.
    ('00000000-0000-0000-0000-000000001200', '1200', 'UPI_INWARD_RECEIVABLE', 'SYSTEM', 'D'),  -- Asset: other banks owe us.
    ('00000000-0000-0000-0000-000000001900', '1900', 'RECON_SUSPENSE',        'SYSTEM', 'D'),  -- Asset: unexplained differences.
    ('00000000-0000-0000-0000-000000002200', '2200', 'UPI_OUTWARD_CLEARING',  'SYSTEM', 'C');  -- Liability: owed to the network.
