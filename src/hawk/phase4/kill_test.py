"""kill_test.py - Phase 4: kill Debezium and Kafka during traffic, then compare Postgres with Kafka.

What this script does:
  1. Starts the real ledger (the built jar; Flyway adds the V5 outbox on first start).
  2. Registers the Debezium outbox connector (connect/hawk-outbox-connector.json).
  3. Starts the verifying consumer (verifier.py) as its own process.
  4. Sends on-us payments from many threads. During the traffic it:
       - HARD-kills Kafka Connect (Debezium), waits, starts it again
       - HARD-kills Kafka itself, waits, starts it again
       - HARD-kills the verifier, waits, starts it again
     Payments must keep working the whole time (Kafka is not needed to move money).
  5. Deliberately creates a gap: sends forged events for a fake account with seq 1, 2, 4
     (and 2 twice). The verifier must report exactly "expected 3, got 4".
  6. Compares, using only SQL and the verifier's file:
       - every outbox row reached Kafka (nothing lost)
       - every Kafka event has its outbox row (nothing invented), apart from the forged ones
       - no real account has a gap, and each test account's last seq = its last_seq in Postgres
Before running (once):
  docker compose --env-file versions.env --profile core up -d postgres kafka connect
  cd ledger; .\\mvnw.cmd -q -DskipTests package; cd ..
Run:    uv run python -m hawk.phase4.kill_test
Result: printed, and saved to data/phase4/kill_report.json. Exit code 0 = passed.
Safe to change: the CHANGE ME numbers.
"""

from __future__ import annotations

import atexit  # Stops our child processes even if this script crashes.
import json
import random
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import psycopg
from confluent_kafka import Producer

from hawk.phase3.kill_test import JAR, LEDGER, OWNER_DSN, Ledger, send_with_retry  # Reuse Phase 3's ledger runner.
import hawk.phase3.kill_test as phase3

# Folders and addresses.
ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "data" / "phase4"
CONNECT = "http://127.0.0.1:8083/connectors/hawk-outbox"
COMPOSE = ["docker", "compose", "--env-file", str(ROOT / "versions.env"), "-f", str(ROOT / "compose.yaml"), "--profile", "core"]

ACCOUNTS = 20  # CHANGE ME: test accounts.
OPENING_PAISE = 1_000_000  # CHANGE ME: Rs 10,000 each.
PAYMENTS = 600  # CHANGE ME: on-us payments to send.
THREADS = 12  # CHANGE ME: client threads.
KILL_CONNECT_AT = 120  # CHANGE ME: kill Debezium after this many answers...
KILL_KAFKA_AT = 300  # ...Kafka after this many...
KILL_VERIFIER_AT = 450  # ...and the verifier after this many.
DOWN_SECONDS = 6  # How long each victim stays dead.
PAUSE_BETWEEN = 0.2  # CHANGE ME: seconds each client waits between payments (keeps traffic going through every kill).
CATCH_UP_TIMEOUT = 240  # Seconds allowed for Kafka to catch up with Postgres afterwards.


# Runs one docker compose command.
def compose(*args: str) -> None:
    subprocess.run([*COMPOSE, *args], check=True, capture_output=True)


# Gives Debezium its settings (again, if necessary).
def register_connector() -> None:
    """PUT the connector config (create or update), then wait until it and its task are RUNNING."""
    config = {k: v for k, v in json.loads((ROOT / "connect" / "hawk-outbox-connector.json").read_text()).items()
              if not k.startswith("_")}  # Drop our note fields.
    deadline = time.time() + 180
    while time.time() < deadline:
        try:
            httpx.put(f"{CONNECT}/config", json=config, timeout=10).raise_for_status()
            if connector_running():
                print("connector RUNNING")
                return
        except httpx.HTTPError:
            pass  # Connect is still starting.
        time.sleep(2)
    raise RuntimeError("connector never reached RUNNING")


# Is Debezium itself running, and also its task?
def connector_running() -> bool:
    try:
        s = httpx.get(f"{CONNECT}/status", timeout=5).json()
    except (httpx.HTTPError, ValueError):  # Connect still starting: no answer, or not JSON yet.
        return False
    if "connector" not in s:  # e.g. {"error_code": 404, ...} while Connect reloads its configs.
        return False
    return s["connector"]["state"] == "RUNNING" and bool(s["tasks"]) and s["tasks"][0]["state"] == "RUNNING"


# After a crash the task may stay FAILED. Ask for a restart until it runs.
def heal_connector(restarts: list[str]) -> None:
    """An operator's job after an outage: restart the task if it FAILED (it does not always retry by itself)."""
    deadline = time.time() + 180
    while time.time() < deadline:
        try:
            if connector_running():
                return
            httpx.post(f"{CONNECT}/restart?includeTasks=true&onlyFailed=true", timeout=10)
            restarts.append(time.strftime("%H:%M:%S"))
        except httpx.HTTPError:
            pass
        time.sleep(3)
    raise RuntimeError("connector did not recover")


# Starts and kills our small checking program.
class Verifier:
    """Runs verifier.py as a separate process that can be hard-killed."""

    def __init__(self, db_path: Path, group: str) -> None:
        self.db_path, self.group, self.proc, self.runs = db_path, group, None, 0

    def start(self) -> None:
        self.runs += 1
        log = open(OUT / f"verifier-run{self.runs}.log", "w", encoding="utf-8")
        self.proc = subprocess.Popen([sys.executable, "-m", "hawk.phase4.verifier", "--db", str(self.db_path),
                                      "--group", self.group], stdout=log, stderr=subprocess.STDOUT)

    def kill(self) -> None:
        self.proc.kill()  # CAREFUL: hard kill, mid-batch.
        self.proc.wait()

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=30)


# Sends events with a hole on purpose (1, 2, 2, 4). The verifier must notice that 3 is missing.
def forge_gap(acct: str) -> list[str]:
    """Sends events with seq 1, 2, 2 (same event twice) and 4 for a fake account. Seq 3 is 'lost'."""
    producer = Producer({"bootstrap.servers": "127.0.0.1:29092"})
    ids = [str(uuid.uuid4()) for _ in range(3)]
    for seq, eid in [(1, ids[0]), (2, ids[1]), (2, ids[1]), (4, ids[2])]:
        body = {"event_id": eid, "event_type": "test.forged", "schema_version": 1, "account_id": acct,
                "account_seq": seq}
        producer.produce("hawk.ledger.entries.v1", key=acct, value=json.dumps(body))
    producer.flush(30)
    return ids


# The whole test.
def main() -> int:
    if not JAR.exists():
        print(f"missing {JAR}; build it first (see this file's header)")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    phase3.OUT = OUT  # Ledger logs go to data/phase4.
    ledger = Ledger()
    atexit.register(ledger.stop)  # No orphan ledger if we crash.
    ledger.start()  # First start also runs Flyway V5 (outbox, triggers, CDC login, publication).
    # Preparations: Debezium, the verifier, accounts.
    register_connector()
    run_id = time.strftime("%Y%m%d-%H%M%S")
    verifier = Verifier(OUT / f"verifier-{run_id}.sqlite", f"hawk-verifier-{run_id}")  # New group = read from the start.
    atexit.register(verifier.stop)
    verifier.start()
    rng = random.Random(4)

    accounts = []
    for i in range(ACCOUNTS):
        r = httpx.post(f"{LEDGER}/v1/accounts", json={"name": f"phase4 {i}", "kind": "CUSTOMER",
                                                      "openingDepositPaise": OPENING_PAISE})
        r.raise_for_status()
        accounts.append(r.json()["id"])

    answered = 0
    answered_while_down = {"connect": 0, "kafka": 0}  # Proof that money keeps moving without Kafka.
    down: set[str] = set()
    # down = what is broken right now. Payments answered in that time are counted.
    lock = threading.Lock()
    restarts: list[str] = []
    give_up_at = time.time() + 900

    # One payment between two of our customers.
    def one_payment(i: int) -> None:
        nonlocal answered
        a, b = rng.sample(accounts, 2)
        body = {"type": "ON_US", "fromAccount": a, "toAccount": b, "amountPaise": rng.randint(100, 5_000)}
        with httpx.Client() as client:
            send_with_retry(client, f"p4-{uuid.uuid4()}", body, give_up_at)
        with lock:
            answered += 1
            for name in down:
                answered_while_down[name] += 1

    # Waits until n payments have been answered.
    def wait_for(n: int) -> None:
        while answered < n:
            time.sleep(0.05)

    # The plan: kill Debezium, then Kafka, then the verifier, each for some seconds.
    def chaos() -> None:
        wait_for(KILL_CONNECT_AT)
        compose("kill", "connect")  # Hard kill (SIGKILL). Debezium's saved position is behind.
        down.add("connect")
        print("Debezium KILLED")
        time.sleep(DOWN_SECONDS)
        compose("start", "connect")
        down.discard("connect")
        heal_connector(restarts)
        print("Debezium back")
        wait_for(KILL_KAFKA_AT)
        compose("kill", "kafka")  # Hard kill of the only broker.
        down.add("kafka")
        print("Kafka KILLED")
        time.sleep(DOWN_SECONDS)
        compose("start", "kafka")
        down.discard("kafka")
        heal_connector(restarts)
        print("Kafka back")
        wait_for(KILL_VERIFIER_AT)
        verifier.kill()
        print("verifier KILLED")
        time.sleep(DOWN_SECONDS)
        verifier.start()

    # A flag: all kills are done.
    chaos_done = threading.Event()

    def chaos_then_flag() -> None:
        try:
            chaos()
        finally:
            chaos_done.set()

    # Each thread keeps sending until enough payments are made and the chaos is over.
    def worker(w: int) -> None:
        """Sends payments until at least PAYMENTS are done AND every kill has happened (traffic spans all kills)."""
        i = 0
        while answered < PAYMENTS or not chaos_done.is_set():
            one_payment(w * 100_000 + i)
            i += 1
            time.sleep(PAUSE_BETWEEN)

    # Start the chaos and the payments at the same time.
    chaos_thread = threading.Thread(target=chaos_then_flag)
    chaos_thread.start()
    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        for f in [pool.submit(worker, w) for w in range(THREADS)]:
            f.result()
    chaos_thread.join()
    heal_connector(restarts)

    # Then the planted hole.
    fake_acct = f"forged-{run_id}"
    forged_ids = forge_gap(fake_acct)

    # ---- Wait until the verifier has every outbox event (or time runs out).
    vdb_path = verifier.db_path
    # Wait until the verifier has seen every event that Postgres has.
    with psycopg.connect(OWNER_DSN) as db:
        deadline = time.time() + CATCH_UP_TIMEOUT
        while True:
            outbox_n = db.execute("SELECT count(*) FROM outbox").fetchone()[0]
            with sqlite3.connect(vdb_path) as v:
                seen = v.execute("SELECT count(*) FROM events WHERE event_type <> 'test.forged'").fetchone()[0]
                forged_seen = v.execute("SELECT count(*) FROM events WHERE event_id IN (?,?,?)", forged_ids).fetchone()[0]
            if seen >= outbox_n and forged_seen == 3:
                break
            if time.time() > deadline:
                print(f"NOT CAUGHT UP: outbox {outbox_n}, verifier {seen}")
                break
            time.sleep(2)
        # Compare and write the report.
        report = compare(db, vdb_path, accounts, fake_acct, {**answered_while_down, "total": answered}, restarts)
    verifier.stop()
    ledger.stop()
    (OUT / "kill_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print("PASSED" if report["passed"] else "FAILED")
    return 0 if report["passed"] else 1


# The judge: Postgres against Kafka.
def compare(db, vdb_path: Path, accounts: list[str], fake_acct: str, while_down: dict, restarts: list[str]) -> dict:
    problems: list[str] = []
    # Event ids on both sides.
    outbox_ids = {str(r[0]) for r in db.execute("SELECT id FROM outbox")}
    v = sqlite3.connect(vdb_path)
    kafka_ids = {r[0] for r in v.execute("SELECT event_id FROM events WHERE event_type <> 'test.forged'")}
    # In Postgres but not in Kafka = lost. The other way round = invented. Both must be empty.
    lost = outbox_ids - kafka_ids
    invented = kafka_ids - outbox_ids
    if lost:
        problems.append(f"{len(lost)} committed events never reached Kafka, e.g. {sorted(lost)[:3]}")
    if invented:
        problems.append(f"{len(invented)} Kafka events have no outbox row, e.g. {sorted(invented)[:3]}")

    # Holes in the numbering.
    gaps = v.execute("SELECT account_id, expected, got FROM gaps").fetchall()
    healed_gaps = [g for g in gaps if not g[0].startswith("forged-")]  # Out-of-order arrivals that later filled in.
    our_forged = [g for g in gaps if g[0] == fake_acct]
    # An OPEN gap = a real account still paused at the end: an event truly missing.
    open_gaps = v.execute("SELECT account_id, last_seq FROM accounts WHERE paused = 1 AND account_id NOT LIKE 'forged-%'").fetchall()
    if open_gaps:
        problems.append(f"real accounts with OPEN gaps: {open_gaps[:5]}")
    # Our planted hole must be found, exactly there.
    if our_forged != [(fake_acct, 3, 4)]:
        problems.append(f"deliberate gap not detected as expected 3 got 4: {our_forged}")
    # Any other problem the verifier wrote down.
    for kind, eid, detail in v.execute("SELECT kind, event_id, detail FROM problems"):
        problems.append(f"{kind}: {detail}")

    # Each test account: Kafka's last seq = Postgres's last_seq, and it started at 1.
    for acct in accounts:
        # The last number of every account must be the same on both sides.
        pg_last = db.execute("SELECT last_seq FROM account_balances WHERE account_id = %s", (acct,)).fetchone()[0]
        row = v.execute("SELECT last_seq, paused, started_midstream FROM accounts WHERE account_id = ?", (acct,)).fetchone()
        if row != (pg_last, 0, 0):
            problems.append(f"account {acct}: postgres last_seq {pg_last}, verifier {row}")

    # Duplicates are allowed. They must only be recognised.
    dups = v.execute("SELECT coalesce(max(n), 0) FROM counters WHERE name = 'duplicates'").fetchone()[0]
    by_topic = dict(v.execute("SELECT topic, count(*) FROM events WHERE event_type <> 'test.forged' GROUP BY topic").fetchall())
    return {
        "passed": not problems,
        "outbox_rows": len(outbox_ids),
        "unique_events_in_kafka": len(kafka_ids),
        "events_by_topic": by_topic,
        "lost": len(lost),
        "invented": len(invented),
        "duplicates_delivered_and_ignored": dups,
        "payments_answered_while_debezium_down": while_down["connect"],
        "payments_answered_while_kafka_down": while_down["kafka"],
        "payments_sent": while_down["total"],
        "connector_task_restarts_requested": len(restarts),
        "deliberate_gap_detected": our_forged,
        "temporary_gaps_healed_by_replay": len(healed_gaps),
        "events_held_while_paused": v.execute("SELECT coalesce(max(n), 0) FROM counters WHERE name = 'events_held_after_gap'").fetchone()[0],
        "test_accounts_checked": len(accounts),
        "problems": problems[:50],
    }


if __name__ == "__main__":
    sys.exit(main())
