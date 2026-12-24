-- =============================================================================
-- V7__audit_login.sql - Phase 6: the read-only login used by `hawk prove`, the final judge.
--
-- What this file does: creates the login hawk_audit, which may READ every table in the ledger
--   database (the books, the outbox, the recon schema) and may WRITE NOTHING at all.
-- Why it exists: a judge that can change the evidence is not a judge. `hawk prove` connects
--   with this login, so even a bug in prove (or someone misusing it) cannot touch a single row.
--   Compare: hawk_ledger (the app) writes the books; hawk_recon writes only its own recon tables;
--   hawk_audit writes nothing.
-- Safe to change: add GRANT SELECT lines for new tables (new phases must remember this, or
--   prove fails with "permission denied", which is loud and safe).
-- CAREFUL: never GRANT INSERT, UPDATE, DELETE or TRUNCATE to ${auditUser}.
--   The Java test AuditLoginTest checks that it has none of them.
-- =============================================================================

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${auditUser}') THEN
        CREATE ROLE ${auditUser} LOGIN PASSWORD '${auditPassword}';  -- No special powers (the defaults).
    END IF;
    -- GRANT CONNECT needs the database name, which differs between the stack and the tests.
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO ${auditUser}', current_database());
END
$$;

-- Read access to every table that exists now, in both schemas.
GRANT USAGE ON SCHEMA public, recon TO ${auditUser};             -- May look inside the schemas...
GRANT SELECT ON ALL TABLES IN SCHEMA public TO ${auditUser};     -- ...and read every ledger table...
GRANT SELECT ON ALL TABLES IN SCHEMA recon TO ${auditUser};      -- ...and every recon table.

-- The login can never be the "owner" of anything, so it can never ALTER or DROP a table either.
-- Default privileges are NOT used on purpose: a new table should be granted by hand in its
-- migration, so adding it to the judge's view is a visible decision.
