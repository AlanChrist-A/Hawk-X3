-- =============================================================================
-- 03-switch-db.sql - the UPI switch's own database and login (Phase 3).
--
-- What this file does: creates the hawk_switch login and the switch_sim database it owns.
-- Why a separate database: the switch holds the network TRUTH. The ledger must never be
--   able to read it, or it could "cheat" instead of asking the switch over HTTP.
-- Who runs it: the Postgres container, ONCE, on the very first start of an empty volume.
--   For a volume that already exists, run these lines once by hand:
--     docker compose --env-file versions.env exec postgres psql -U hawk -f /docker-entrypoint-initdb.d/03-switch-db.sql
-- What fills it: the switch creates its table itself on start-up (src/hawk/switch/store.py).
-- Safe to change: names, together with SWITCH_DB_DSN in compose.yaml.
-- =============================================================================

-- CAREFUL: local-only practice password. Never reuse it anywhere real.
CREATE ROLE hawk_switch LOGIN PASSWORD 'switch_local_only';

-- The switch owns its database, so it can create its own table there.
CREATE DATABASE switch_sim OWNER hawk_switch;

-- CAREFUL: by default EVERY login may connect to a new database (the PUBLIC group has CONNECT).
-- Removing that means the ledger login (hawk_ledger) cannot even open a connection to the truth.
REVOKE CONNECT ON DATABASE switch_sim FROM PUBLIC;
