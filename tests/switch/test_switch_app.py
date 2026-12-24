"""test_switch_app.py - tests for the UPI Switch Simulator on its own (no ledger).

What it proves: the switch's promises that the ledger's safety depends on:
  - the same RRN is never paid twice (pay is idempotent)
  - VOID blocks an RRN forever, and a late payment can never beat a VOID
  - VOID after a payment answers ALREADY_SUCCESS / ALREADY_FAILED (never "voided")
  - an outward payment can be refunded once, and only if it succeeded
  - "status down" really answers 503, and unknown RRNs are NOT_FOUND (not FAILED)
Needs: a Postgres you can create databases in. By default the compose Postgres:
  docker compose --env-file versions.env --profile core up -d postgres
  uv run pytest tests/switch -q
  Another server: set HAWK_TEST_PG_ADMIN_DSN.
"""

from __future__ import annotations

import os
import threading
import time
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient  # Calls the app in-process, no real port.

from hawk.switch.app import create_app

# CHANGE ME: admin connection used only to create and drop the throwaway test database.
ADMIN_DSN = os.environ.get("HAWK_TEST_PG_ADMIN_DSN", "postgresql://hawk:hawk_local_only@127.0.0.1:5442/postgres")
TEST_DB = "switch_sim_pytest"  # Dropped and re-created for every test run.


@pytest.fixture(scope="session")
# A throw-away database for these tests.
def dsn() -> str:
    """A fresh, empty database for this test run."""
    try:
        admin = psycopg.connect(ADMIN_DSN, autocommit=True)  # CREATE DATABASE cannot run inside a transaction.
    except psycopg.OperationalError as e:  # Fail loudly: a skipped safety test proves nothing.
        pytest.fail(f"cannot reach Postgres at {ADMIN_DSN}; start it first (see this file's header): {e}")
    with admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB}")  # Name is a constant above, never user input.
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    return ADMIN_DSN.rsplit("/", 1)[0] + "/" + TEST_DB  # Same server, test database.


@pytest.fixture
# A test client: it calls the app directly, without a network.
def client(dsn: str):
    """The switch app with the inward delivery loop OFF (there is no ledger in these tests)."""
    app = create_app(dsn=dsn, ledger_url="http://unused", deliver=False)
    with TestClient(app) as c:  # "with" runs start-up (creates the table) and shutdown.
        yield c
        c.post("/sim/admin/faults", json={"mode": "NONE", "count": 0})  # Leave no fault behind.


# A new payment number (RRN).
def rrn() -> str:
    return "T" + uuid.uuid4().hex[:15].upper()  # A unique test RRN.


# Sends one payment.
def pay(client: TestClient, r: str, amount: int = 1_000) -> dict:
    return client.post("/sim/upi/pay", json={"rrn": r, "payer_account": "acct-1", "payee_vpa": "x@bank",
                                             "amount_paise": amount}).json()


# What the simulator itself remembers about it.
def truth_of(client: TestClient, r: str) -> dict | None:
    return next((row for row in client.get("/sim/admin/truth").json() if row["rrn"] == r), None)


# The same number twice: the second time only the old answer comes back.
def test_same_rrn_is_never_paid_twice(client):
    r = rrn()
    assert pay(client, r)["status"] == "SUCCESS"
    assert pay(client, r, amount=999_999)["status"] == "SUCCESS"  # A retry, even with other data, changes nothing.
    assert truth_of(client, r)["amount_paise"] == 1_000  # Still the first amount: one payment.


# "I do not know it" is different from "it failed". Mixing them up loses money.
def test_unknown_rrn_is_not_found_not_failed(client):
    assert client.get(f"/sim/upi/status/{rrn()}").json()["status"] == "NOT_FOUND"


# After a void this number can never be paid.
def test_void_blocks_an_rrn_forever(client):
    r = rrn()
    assert client.post(f"/sim/upi/void/{r}").json()["result"] == "VOIDED"
    assert pay(client, r)["status"] == "VOIDED"  # The payment arrives later: refused.
    assert client.post(f"/sim/upi/void/{r}").json()["result"] == "VOIDED"  # VOID is safe to repeat.
    assert truth_of(client, r)["amount_paise"] is None  # No money ever recorded.


# Too late for a void: tell the truth about what happened.
def test_void_after_a_payment_reports_what_really_happened(client):
    ok, declined = rrn(), rrn()
    pay(client, ok)
    assert client.post(f"/sim/upi/void/{ok}").json()["result"] == "ALREADY_SUCCESS"
    client.post("/sim/admin/faults", json={"mode": "DECLINE", "count": 1})
    assert pay(client, declined)["status"] == "FAILED"
    assert client.post(f"/sim/upi/void/{declined}").json()["result"] == "ALREADY_FAILED"


# The payment is slow, and the void overtakes it. The void must win.
def test_a_late_payment_never_beats_a_void(client):
    r = rrn()
    client.post("/sim/admin/faults", json={"mode": "LATE", "count": 1, "delay_ms": 800})
    late = threading.Thread(target=pay, args=(client, r))  # Stuck "in the network" for 0.8 s.
    late.start()
    time.sleep(0.2)  # Hawk gives up waiting and VOIDs while it is still travelling.
    assert client.post(f"/sim/upi/void/{r}").json()["result"] == "VOIDED"
    late.join()  # The late copy lands now...
    assert truth_of(client, r)["status"] == "VOIDED"  # ...and is refused: no money moved.


# "Fail once" means exactly once.
def test_fault_count_is_used_up(client):
    client.post("/sim/admin/faults", json={"mode": "DECLINE", "count": 1})
    assert pay(client, rrn())["status"] == "FAILED"  # The one declined payment.
    assert pay(client, rrn())["status"] == "SUCCESS"  # Back to normal.


# 503 = I cannot answer now. The bank must wait, not guess.
def test_status_down_answers_503(client):
    client.post("/sim/admin/faults", json={"mode": "NONE", "count": 0, "status_down": True})
    assert client.get(f"/sim/upi/status/{rrn()}").status_code == 503
    assert client.post(f"/sim/upi/void/{rrn()}").status_code == 503


# A refund only once, and only for a payment that worked.
def test_refund_only_once_and_only_for_success(client):
    ok, declined = rrn(), rrn()
    pay(client, ok, amount=4_200)
    reply = client.post("/sim/admin/refund", json={"original_rrn": ok})
    assert reply.status_code == 200
    refund = truth_of(client, reply.json()["rrn"])
    assert (refund["direction"], refund["payee"], refund["amount_paise"]) == ("INWARD", "acct-1", 4_200)  # Back to the payer.
    assert client.post("/sim/admin/refund", json={"original_rrn": ok}).status_code == 409  # Second refund refused.
    client.post("/sim/admin/faults", json={"mode": "DECLINE", "count": 1})
    pay(client, declined)
    assert client.post("/sim/admin/refund", json={"original_rrn": declined}).status_code == 409  # Nothing to refund.
