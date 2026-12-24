"""test_prove_database.py - corrupt a REAL test database and confirm `hawk prove` fails (IMPLEMENTATION_PLAN Phase 6).

What it does:
  1. Builds a throwaway database in the compose Postgres from the SAME migration files the ledger
     uses (V1..V7), then seeds a small correct bank with plain SQL: deposits, an on-us payment,
     an outward payment (PENDING -> POSTED) and an inward payment. The V2/V5 triggers fill in
     sequence numbers, balances and outbox events exactly as they do for the real app.
  2. Runs the REAL loader (sources.load_postgres, as hawk_audit) and every check: all must PASS.
  3. For each corruption: copies the seeded database (CREATE DATABASE ... TEMPLATE), proves the
     database's own guards REFUSE the change, then switches the guards off as the superuser
     (session_replication_role = replica, what an attacker or a bad restore could do), makes the
     change, and confirms prove FAILS on the right check.
Why both halves matter: the guards stop mistakes at write time; prove catches whatever got past
  them anyway (a superuser, a bad backup restore, a bug in a trigger).
Needs: the compose Postgres on 127.0.0.1:5442 (docker compose --env-file versions.env --profile core up -d postgres).
  Without it the test is SKIPPED, unless HAWK_REQUIRE_DB=1 (the chaos runner sets it), then it FAILS.
Run: uv run pytest tests/prove/test_prove_database.py -q
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pytest
from psycopg import sql  # Safe quoting for database names (they cannot be query parameters).

from hawk.prove import checks, sources
from hawk.prove.snapshot import KafkaEvent, Snapshot, SwitchTxn
from prove_bank import add_silver_gold  # Phase 8: the correct silver and gold for a snapshot.

# Folders: the real migration files are used, not copies.
ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "ledger" / "src" / "main" / "resources" / "db" / "migration"
# CAREFUL: local-only logins. The owner (a superuser) is used ONLY to build and corrupt the test databases.
OWNER = {"host": "127.0.0.1", "port": 5442, "user": "hawk", "password": "hawk_local_only"}
AUDIT = {"host": "127.0.0.1", "port": 5442, "user": "hawk_audit", "password": "audit_local_only"}  # What prove uses.
# The same values Flyway pastes in (application.yaml, local fallbacks).
PLACEHOLDERS = {"ledgerAppUser": "hawk_ledger", "ledgerAppPassword": "ledger_app_local_only", "cdcUser": "hawk_cdc",
                "cdcPassword": "cdc_local_only", "reconUser": "hawk_recon", "reconPassword": "recon_local_only",
                "auditUser": "hawk_audit", "auditPassword": "audit_local_only",
                "riskUser": "hawk_risk", "riskPassword": "risk_local_only"}
# Two customers and three accounts of the bank.
A, B = "aaaaaaaa-1111-0000-0000-00000000000a", "bbbbbbbb-1111-0000-0000-00000000000b"
RBI, RECV, CLEAR = (f"00000000-0000-0000-0000-00000000{c}" for c in ("1000", "1200", "2200"))
RUN = uuid.uuid4().hex[:8]  # So two test runs never share database names.
# The name of the throw-away database. RUN makes it different each time.
SEED = "prove_seed_" + RUN


# A connection with all rights.
def owner(db: str, **kw) -> psycopg.Connection:
    return psycopg.connect(dbname=db, connect_timeout=3, **OWNER, **kw)


# The address for the login that may only read.
def audit_dsn(db: str) -> str:
    """prove's loader takes a connection string; build it with psycopg's own helper."""
    return psycopg.conninfo.make_conninfo(dbname=db, **{k: str(v) for k, v in AUDIT.items()})


# Builds all tables with our own SQL files, like Flyway does.
def migrate(db: str) -> None:
    """Runs every migration in version order, one transaction each, the way Flyway does."""
    files = sorted(MIGRATIONS.glob("V*__*.sql"), key=lambda p: int(re.match(r"V(\d+)__", p.name).group(1)))
    with owner(db, autocommit=True) as conn:
        # prove reads when V5 (the outbox) was installed from Flyway's own history table.
        conn.execute("CREATE TABLE flyway_schema_history (version TEXT, installed_on TIMESTAMP, success BOOLEAN)")
        for f in files:
            text = f.read_text(encoding="utf-8")
            text = re.sub(r"\$\{(\w+)\}", lambda m: PLACEHOLDERS[m.group(1)], text)  # Fill ${...} like Flyway.
            with conn.transaction():
                conn.execute(text)  # No parameters, so several statements in one go are allowed.
                version = re.match(r"V(\d+)__", f.name).group(1)
                conn.execute("INSERT INTO flyway_schema_history VALUES (%s, localtimestamp - interval '1 hour', true)",
                             (version,))
        conn.execute("GRANT SELECT ON flyway_schema_history TO hawk_audit")


# Fills in a few correct payments.
def seed(db: str) -> None:
    """A small correct bank, written with the same INSERTs the ledger app makes."""
    with owner(db) as conn:
        q = conn.execute
        with conn.transaction():  # Two customers.
            q("INSERT INTO accounts (id, name, kind, normal_side) VALUES (%s, 'seed A', 'CUSTOMER', 'C'), "
              "(%s, 'seed B', 'CUSTOMER', 'C')", (A, B))
            q("INSERT INTO account_balances (account_id) VALUES (%s), (%s)", (A, B))
        for acct, amount in ((A, 10_000), (B, 5_000)):  # Opening deposits: DR 1000 RBI / CR customer.
            with conn.transaction():
                j = q("INSERT INTO journals (id, kind) VALUES (gen_random_uuid(), 'OPENING_DEPOSIT') RETURNING id").fetchone()[0]
                q("INSERT INTO ledger_entries (id, journal_id, account_id, side, amount_paise) VALUES "
                  "(gen_random_uuid(), %s, %s, 'D', %s), (gen_random_uuid(), %s, %s, 'C', %s)", (j, RBI, amount, j, acct, amount))

        # Helper: one payment with its history and its journal.
        def pay(ptype, frm, to, amount, state, rrn, journal, debit, credit, key=None):
            with conn.transaction():  # Payment, its first history row, its journal (and key) together.
                pid = q("""INSERT INTO payments (id, type, from_account, to_account, amount_paise, state, rrn, counterparty)
                           VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (ptype, frm, to, amount, state, rrn, None if ptype == "ON_US" else "x@otherbank")).fetchone()[0]
                q("INSERT INTO payment_transitions (id, payment_id, from_state, to_state, reason) "
                  "VALUES (gen_random_uuid(), %s, NULL, %s, 'seed')", (pid, state))
                j = q("INSERT INTO journals (id, payment_id, kind) VALUES (gen_random_uuid(), %s, %s) RETURNING id",
                      (pid, journal)).fetchone()[0]
                q("INSERT INTO ledger_entries (id, journal_id, account_id, side, amount_paise) VALUES "
                  "(gen_random_uuid(), %s, %s, 'D', %s), (gen_random_uuid(), %s, %s, 'C', %s)",
                  (j, debit, amount, j, credit, amount))
                if key:
                    q("INSERT INTO idempotency_keys (key, request_hash, payment_id, response_status) VALUES (%s, 'h', %s, 201)",
                      (key, pid))
            return pid

        # One payment inside the bank, one out, one in.
        pay("ON_US", A, B, 1_000, "POSTED", None, "ON_US", A, B, key="seed-key-1")
        out = pay("OUTWARD", A, None, 2_000, "PENDING", "RSEED1", "OUTWARD_DEBIT", A, CLEAR, key="seed-key-2")
        with conn.transaction():  # The network said SUCCESS: PENDING -> POSTED.
            q("UPDATE payments SET state = 'POSTED' WHERE id = %s", (out,))
            q("INSERT INTO payment_transitions (id, payment_id, from_state, to_state, reason) "
              "VALUES (gen_random_uuid(), %s, 'PENDING', 'POSTED', 'seed: network said SUCCESS')", (out,))
        pay("INWARD", None, B, 700, "POSTED", "RSEED2", "INWARD_CREDIT", RECV, B)


# Runs the judge on one database.
def judge(db: str) -> dict[str, checks.Result]:
    """The real loader as hawk_audit, plus a network log and a Kafka that agree with the seed."""
    snap = Snapshot()
    sources.load_postgres(snap, audit_dsn(db))
    now = datetime.now(timezone.utc)
    # What the network would say about these payments.
    snap.switch = [SwitchTxn("RSEED1", "OUTWARD", "SUCCESS", 2_000, now), SwitchTxn("RSEED2", "INWARD", "SUCCESS", 700, now)]
    snap.kafka = [KafkaEvent(o.id, "hawk.ledger.x.v1", "x") for o in snap.outbox]  # As if Kafka got everything.
    snap.messages, snap.kafka_marks, snap.bronze, snap.dlq = [], {}, [], []  # Phase 7: an empty lake (P19/P20 are tested in test_checks.py).
    add_silver_gold(snap)  # Phase 8: a correct silver and gold built from what the REAL loader read (version, created_at, currency).
    return {r.id: r for r in checks.run_all(snap)}


@pytest.fixture(scope="module")
# Builds one good database. Each test then gets a fast copy of it.
def seeded():
    try:
        conn = owner("postgres", autocommit=True)  # CREATE / DROP DATABASE need autocommit.
    except psycopg.OperationalError as ex:
        # In the big test a missing database is a failure. On a laptop without Docker it is only skipped.
        if os.environ.get("HAWK_REQUIRE_DB"):
            pytest.fail(f"compose Postgres is required but not reachable: {ex}")
        pytest.skip(f"compose Postgres not running: {ex}")
    made = [SEED]
    with conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(SEED)))
        try:
            migrate(SEED)
            seed(SEED)

            # TEMPLATE = Postgres copies the whole database in one step.
            def copy(name: str) -> str:
                """A fresh copy of the seeded bank (a template copy is a fast file copy)."""
                db = "prove_" + name + "_" + RUN
                conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(db), sql.Identifier(SEED)))
                made.append(db)
                return db

            yield copy
        finally:
            # Tidy up: delete only the databases made here.
            for db in made:
                conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db)))


# The healthy database passes every check.
def test_the_seeded_bank_passes(seeded):
    results = judge(SEED)
    assert {k: r.examples for k, r in results.items() if r.status != "PASS"} == {}
    assert results["P12"].measured["outbox_events"] > 0  # The real V5 triggers made events.


# (name, SQL the guards must refuse, check that must then FAIL). Values are passed as parameters.
CORRUPTIONS = [
    ("entry_amount", "UPDATE ledger_entries SET amount_paise = amount_paise + 1 WHERE account_id = %(B)s "
                     "AND journal_id IN (SELECT id FROM journals WHERE kind = 'ON_US')", "P01"),
    ("stored_balance", "UPDATE account_balances SET balance_paise = balance_paise + 100 WHERE account_id = %(A)s", "P03"),
    ("event_deleted", "DELETE FROM outbox WHERE id = (SELECT id FROM outbox WHERE aggregatetype = 'entries' "
                      "ORDER BY created_at LIMIT 1)", "P12"),
    ("history_deleted", "DELETE FROM payment_transitions WHERE to_state = 'PENDING'", "P08"),
    ("entry_deleted", "DELETE FROM ledger_entries WHERE account_id = %(RECV)s", "P01"),
]


@pytest.mark.parametrize("name, change, must_fail", CORRUPTIONS, ids=[c[0] for c in CORRUPTIONS])
# Try to damage it. First the database itself must refuse. Then switch the guards off, damage it, and the judge must notice.
def test_corruption_is_refused_then_caught(seeded, name, change, must_fail):
    db = seeded(name)
    params = {"A": A, "B": B, "RECV": RECV}
    with owner(db) as conn:
        # 1. With the guards on, the database itself refuses (H2 / H7 triggers).
        with pytest.raises(psycopg.Error):
            with conn.transaction():
                conn.execute(change, params)
        # 2. CAREFUL: guards off, as only a superuser can do. This is the attack prove must catch.
        with conn.transaction():
            conn.execute("SET LOCAL session_replication_role = replica")  # Skips every trigger in this transaction.
            changed = conn.execute(change, params).rowcount
    assert changed > 0  # The corruption really happened.
    # Now ask the judge.
    results = judge(db)
    assert results[must_fail].status == "FAIL", f"prove did not notice {name}"
