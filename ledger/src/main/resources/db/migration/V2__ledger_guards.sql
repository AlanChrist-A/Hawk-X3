-- =============================================================================
-- V2__ledger_guards.sql - database guards that make the money rules impossible to break.
--
-- What this file does: adds PL/pgSQL triggers (functions Postgres runs automatically
--   on INSERT/UPDATE/DELETE/TRUNCATE) for these rules:
--     H1  every journal's debits equal its credits   -> checked at COMMIT
--     H2  ledger history is append-only              -> UPDATE/DELETE/TRUNCATE refused
--     H3  amounts are whole paise above zero         -> CHECK in V1, clear message here
--     H6  no customer overdraft                      -> CHECK in V1, fired by the balance update below
--     H7  stored balance = sum of the account's entries -> balances change ONLY through entries
-- Why in the database and not only in Java: any code path (a bug, a script, a person
--   with psql) goes through Postgres. Rules here cannot be skipped by skipping our Java.
-- Who runs it: Flyway, once, after V1.
-- CAREFUL: never edit after it has run. Change rules in a new migration.
-- Known limits (honest):
--   * The table OWNER or a superuser can still DISABLE triggers or set
--     session_replication_role = replica. Phase 2 gives the app its own role that
--     owns nothing and has no UPDATE/DELETE rights, so it cannot do that.
--   * A new balanced pair can still be ADDED to an old journal. That is not an edit of
--     existing lines (H2 holds), but Phase 2 should only ever write whole journals.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- H2: append-only. One shared function that always refuses.
-- ---------------------------------------------------------------------------
CREATE FUNCTION hawk_reject_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    -- TG_OP = which command fired us (UPDATE, DELETE, TRUNCATE); TG_TABLE_NAME = which table.
    RAISE EXCEPTION 'H2 violated: % on % is not allowed, ledger history is append-only. Fix mistakes with a new reversing journal.',
        TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';  -- A standard SQL error code, so callers can recognise the error type.
END;
$$;

-- Row-level: fires once per row someone tries to change or delete.
CREATE TRIGGER ledger_entries_append_only BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION hawk_reject_change();
-- Statement-level: TRUNCATE empties a table without touching rows, so row triggers would miss it.
CREATE TRIGGER ledger_entries_no_truncate BEFORE TRUNCATE ON ledger_entries
    FOR EACH STATEMENT EXECUTE FUNCTION hawk_reject_change();
CREATE TRIGGER journals_append_only BEFORE UPDATE OR DELETE ON journals
    FOR EACH ROW EXECUTE FUNCTION hawk_reject_change();
CREATE TRIGGER journals_no_truncate BEFORE TRUNCATE ON journals
    FOR EACH STATEMENT EXECUTE FUNCTION hawk_reject_change();
-- Balances may change (through entries only, below), but the table may never be emptied.
CREATE TRIGGER account_balances_no_truncate BEFORE TRUNCATE ON account_balances
    FOR EACH STATEMENT EXECUTE FUNCTION hawk_reject_change();

-- ---------------------------------------------------------------------------
-- H3 + H6 + H7: every new entry updates its account's balance and gets the next sequence number.
-- Runs BEFORE the row is stored, so it can fill in account_seq and balance_after.
-- ---------------------------------------------------------------------------
CREATE FUNCTION hawk_apply_entry() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    acc_kind    TEXT;     -- CUSTOMER, MERCHANT or SYSTEM.
    acc_normal  CHAR(1);  -- The side that increases this account.
    delta       BIGINT;   -- How much this entry changes the balance (+ or -).
    new_balance BIGINT;   -- Balance after this entry.
    new_seq     BIGINT;   -- This entry's sequence number for the account.
BEGIN
    -- H3: say clearly why a bad amount is refused. Without this, a negative credit could
    -- first hit the overdraft rule and show a confusing message.
    IF NEW.amount_paise IS NULL OR NEW.amount_paise <= 0 THEN
        RAISE EXCEPTION 'H3 violated: amount must be above zero paise, got %', NEW.amount_paise
            USING ERRCODE = 'check_violation';
    END IF;

    -- Look up the account. (The foreign key would also catch a missing account, but only later.)
    SELECT kind, normal_side INTO acc_kind, acc_normal FROM accounts WHERE id = NEW.account_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Account % does not exist', NEW.account_id USING ERRCODE = 'foreign_key_violation';
    END IF;

    IF acc_kind = 'SYSTEM' THEN
        -- Hot system accounts keep no balance row and no sequence (see V1). Clear anything the caller sent.
        NEW.account_seq := NULL;
        NEW.balance_after := NULL;
        RETURN NEW;  -- Store the row as it is.
    END IF;

    -- Same side as normal = balance goes up; the other side = it goes down.
    delta := CASE WHEN NEW.side = acc_normal THEN NEW.amount_paise ELSE -NEW.amount_paise END;

    -- CAREFUL: this UPDATE is the ONLY way a balance ever changes (H7).
    -- It also LOCKS the balance row until COMMIT, so two payments on one account take turns
    -- and can never both read the same old balance (a "lost update").
    -- If the result would be below zero, the balance_never_negative CHECK fails here (H6).
    UPDATE account_balances
       SET balance_paise = balance_paise + delta,
           last_seq      = last_seq + 1
     WHERE account_id = NEW.account_id
    RETURNING balance_paise, last_seq INTO new_balance, new_seq;

    IF NOT FOUND THEN
        -- A customer/merchant with no balance row would otherwise skip the overdraft check.
        RAISE EXCEPTION 'H7 violated: account % (%) has no balance row', NEW.account_id, acc_kind
            USING ERRCODE = 'restrict_violation';
    END IF;

    -- CAREFUL: overwrite whatever the caller sent. Only the database decides these two values.
    NEW.account_seq := new_seq;
    NEW.balance_after := new_balance;
    RETURN NEW;  -- Store the row with the trusted values.
END;
$$;

CREATE TRIGGER ledger_entries_apply BEFORE INSERT ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION hawk_apply_entry();

-- ---------------------------------------------------------------------------
-- H7: nobody may change, create or delete a balance by hand.
-- ---------------------------------------------------------------------------
CREATE FUNCTION hawk_guard_balance() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        -- A new account must start empty. Money only arrives through a balanced journal.
        IF NEW.balance_paise <> 0 OR NEW.last_seq <> 0 THEN
            RAISE EXCEPTION 'H7 violated: a new balance row must start at 0, got % paise, seq %',
                NEW.balance_paise, NEW.last_seq USING ERRCODE = 'restrict_violation';
        END IF;
        -- System accounts are calculated from entries and must stay lock-free.
        IF (SELECT kind FROM accounts WHERE id = NEW.account_id) = 'SYSTEM' THEN
            RAISE EXCEPTION 'H7 violated: system account % cannot have a balance row', NEW.account_id
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        -- pg_trigger_depth() = how many triggers deep we are. A direct UPDATE by a person or app
        -- is depth 1 (only this trigger). The UPDATE inside hawk_apply_entry is depth 2.
        -- So "depth < 2" means "not coming from a new ledger entry", and is refused.
        IF pg_trigger_depth() < 2 THEN
            RAISE EXCEPTION 'H7 violated: balances change only by inserting ledger entries, never by direct UPDATE'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END IF;

    -- DELETE: removing a balance row would hide money the bank owes.
    RAISE EXCEPTION 'H7 violated: balance rows cannot be deleted' USING ERRCODE = 'restrict_violation';
END;
$$;

CREATE TRIGGER account_balances_guard BEFORE INSERT OR UPDATE OR DELETE ON account_balances
    FOR EACH ROW EXECUTE FUNCTION hawk_guard_balance();

-- ---------------------------------------------------------------------------
-- H1: every journal must balance and have entries, checked at COMMIT.
-- Why at COMMIT: the lines of one journal are inserted one by one. After the first
-- line the journal is always unbalanced for a moment. A DEFERRABLE INITIALLY DEFERRED
-- constraint trigger waits until COMMIT, when all lines are in, and then checks.
-- If it fails, the WHOLE transaction rolls back: journal, lines and balance changes.
-- ---------------------------------------------------------------------------
CREATE FUNCTION hawk_check_journal_balanced() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    jid      UUID;    -- The journal to check.
    debits   BIGINT;  -- Sum of its debit lines.
    credits  BIGINT;  -- Sum of its credit lines.
    lines    BIGINT;  -- How many lines it has.
BEGIN
    -- Fired by either table: pick the journal id from whichever row we got.
    IF TG_TABLE_NAME = 'journals' THEN
        jid := NEW.id;
    ELSE
        jid := NEW.journal_id;
    END IF;

    SELECT COALESCE(SUM(amount_paise) FILTER (WHERE side = 'D'), 0),
           COALESCE(SUM(amount_paise) FILTER (WHERE side = 'C'), 0),
           COUNT(*)
      INTO debits, credits, lines
      FROM ledger_entries
     WHERE journal_id = jid;

    IF lines = 0 THEN  -- A journal header with no lines records nothing and hides a bug.
        RAISE EXCEPTION 'H1 violated: journal % has no entries', jid USING ERRCODE = 'check_violation';
    END IF;
    IF debits <> credits THEN  -- CAREFUL: the core double-entry rule.
        RAISE EXCEPTION 'H1 violated: journal % debits % paise <> credits % paise', jid, debits, credits
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;  -- AFTER triggers ignore the return value.
END;
$$;

-- Checks the journal of every new line, at COMMIT.
CREATE CONSTRAINT TRIGGER ledger_entries_journal_balanced
    AFTER INSERT ON ledger_entries
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION hawk_check_journal_balanced();

-- Checks every new journal, at COMMIT, so an empty journal is caught too.
CREATE CONSTRAINT TRIGGER journals_must_balance
    AFTER INSERT ON journals
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION hawk_check_journal_balanced();
