"""kill_test.py - Phase 3's one REAL crash: hard-kill the ledger during traffic, restart, and check.

What this script does:
  1. Starts the real Ledger Service (the built jar) against the compose Postgres and switch.
  2. Opens test accounts, then turns the switch's CHAOS mode on (random declines, lost
     requests, lost replies, late arrivals).
  3. Sends outward payments from many threads, plus inward payments through the switch.
  4. Part-way through, KILLS the ledger process with no warning (like kill -9 / power loss),
     waits, and starts it again. Clients keep retrying with the SAME Idempotency-Key.
  5. Waits until recovery has finished every PENDING payment and the switch has delivered
     every inward payment.
  6. Checks, using only the database and the switch's truth (never the ledger's own code):
       - no payment is PENDING; every key made at most one payment (H4)
       - every network payment agrees with the switch's truth
       - each test account's balance equals what the switch's truth says it should be
       - all debits = all credits (H1); every balance = sum of its entries (H7)
Why it exists: the Java crash-map tests "crash" at named points with an exception. This run
  shows the same guarantees hold when the operating system kills the real process mid-flight.

Before running (once):
  docker compose --env-file versions.env --profile core up -d --build postgres switch
  cd ledger; .\\mvnw.cmd -q -DskipTests package; cd ..
Run:   uv run python -m hawk.phase3.kill_test
Result: printed, and saved to data/phase3/kill_report.json. Exit code 0 = passed.
Safe to change: the CHANGE ME numbers below.
"""

from __future__ import annotations

import json
import os  # Windows or not: decides how a hard kill reaches the real JVM.
import random
import subprocess  # Starts and kills the ledger process.
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[3]  # The repository folder (src/hawk/phase3/ -> up three).
JAR = ROOT / "ledger" / "target" / "ledger-0.0.1-SNAPSHOT.jar"  # Built by: mvnw -DskipTests package
OUT = ROOT / "data" / "phase3"  # Logs and the report land here (data/ is git-ignored).
LEDGER = "http://127.0.0.1:8080"  # The ledger's API.
SWITCH = "http://127.0.0.1:8090"  # The switch's API (compose.yaml).
# CAREFUL: local-only owner login, used ONLY to read results. The ledger itself uses hawk_ledger.
OWNER_DSN = "postgresql://hawk:hawk_local_only@127.0.0.1:5442/ledger"

ACCOUNTS = 20  # CHANGE ME: test accounts. Fewer = more lock contention per account.
OPENING_PAISE = 1_000_000  # CHANGE ME: Rs 10,000 each, so funds rarely run out.
OUTWARD = 300  # CHANGE ME: outward payments to send.
INWARD = 30  # CHANGE ME: inward payments the switch delivers.
THREADS = 16  # CHANGE ME: client threads sending at the same time.
KILL_AFTER = 100  # CHANGE ME: kill the ledger once this many payments have been answered.
DOWN_SECONDS = 4  # How long the ledger stays dead before it is restarted.
SETTLE_TIMEOUT = 240  # Seconds allowed for recovery to finish everything after the restart.

# Faster recovery for the test run. Same rules, shorter waits than application.yaml.
LEDGER_ARGS = [
    "--hawk.switch.read-timeout=2s",  # CHAOS silent modes last 3 s, longer than this.
    "--hawk.recovery.first-check-after=3s",  # Longer than the read timeout (rule in application.yaml).
    "--hawk.recovery.every=1s",
    "--hawk.recovery.backoff-base=500ms",
    "--hawk.recovery.backoff-max=3s",
    "--hawk.recovery.void-after=8s",  # Safe window: longer than any CHAOS delay (3 s).
]


# Starts, kills and stops the Java ledger as a separate program.
class Ledger:
    """Starts, waits for, and hard-kills the real ledger process.

    CAREFUL (found in Phase 6, Dec 5, 2026): on this laptop `java` on PATH is Oracle's javapath
    launcher. It starts the REAL JVM (D:/JDK/bin/java.exe) as a separate child process. Killing only
    the launcher left the real ledger running, so an earlier "hard kill" killed nothing. Three guards:
      1. kill() and stop() end the whole process TREE (taskkill /T on Windows), so the JVM dies too.
      2. start() refuses to begin if anything already answers on the ledger's port.
      3. start() only says "up" while OUR process is still alive, so an old ledger that is still
         answering can never be mistaken for the new one.
    """

    def __init__(self, extra_args: list[str] | None = None) -> None:
        self.proc: subprocess.Popen | None = None
        self.runs = 0  # How many times it was started.
        # Phase 8: more Spring settings for the next start(), e.g. ["--spring.flyway.target=7"] (Break the Bank
        # starts at V7 and later restarts without it, so Flyway applies V8 mid-run).
        self.extra_args: list[str] = list(extra_args or [])

    # Start it and wait until it answers.
    def start(self) -> None:
        if answers():  # Guard 2: the port must be free, or we would be testing someone else's ledger.
            raise RuntimeError(f"something already answers on {LEDGER}; refusing to start a second ledger")
        # A new log file for each start.
        self.runs += 1
        log = open(OUT / f"ledger-run{self.runs}.log", "w", encoding="utf-8")  # One log file per start.
        self.proc = subprocess.Popen(["java", "-Xmx256m", "-jar", str(JAR), *LEDGER_ARGS, *self.extra_args], stdout=log,
                                     stderr=subprocess.STDOUT)
        # At most 90 seconds.
        deadline = time.time() + 90
        while time.time() < deadline:
            if self.proc.poll() is not None:  # Guard 3: ours died (for example: port already in use).
                raise RuntimeError(f"ledger exited with code {self.proc.returncode}; see {log.name}")
            if answers():  # Ready = the API answers AND it is ours (checked just above).
                print(f"ledger up (start #{self.runs}, pid {self.proc.pid})")
                return
            time.sleep(0.5)
        raise RuntimeError("ledger did not start; see " + log.name)

    # Kill it hard, like a power cut.
    def kill(self) -> None:
        """CAREFUL: a HARD kill of the whole tree (TerminateProcess on Windows, SIGKILL on Linux). No shutdown hooks run."""
        assert self.proc is not None
        kill_tree(self.proc)
        print(f"ledger KILLED (pid {self.proc.pid} and its children)")
        deadline = time.time() + 15  # Guard 1, checked: the API must really be gone.
        # Wait until it really no longer answers.
        while answers():
            if time.time() > deadline:
                raise RuntimeError("the ledger still answers after a hard kill; a child process survived")
            time.sleep(0.2)

    # A normal stop at the end of the test.
    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            kill_tree(self.proc)  # At the very end. A tree kill, so no JVM is left behind (see the class note).


# Does the ledger answer?
def answers() -> bool:
    """True if any ledger answers on LEDGER (a 404 for an unknown account counts as answering)."""
    try:
        return httpx.get(f"{LEDGER}/v1/accounts/{uuid.uuid4()}", timeout=1).status_code == 404
    except httpx.HTTPError:
        return False


# On Windows a program may have children; kill all of them.
def kill_tree(proc: subprocess.Popen) -> None:
    """CAREFUL: hard-kills proc AND every process it started. Waits until proc itself is gone."""
    if os.name == "nt":
        # /F = force (TerminateProcess, like pulling the plug), /T = the whole tree, children included.
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()  # SIGKILL. On Linux/Mac `java` is the JVM itself, so there is no hidden child.
    proc.wait(timeout=30)


# What a phone does: send, and if there is no answer, send again with the SAME key.
def send_with_retry(client: httpx.Client, key: str, body: dict, give_up_at: float) -> dict:
    """
    Sends one payment, retrying with the SAME key through crashes and restarts.
    This is what a well-behaved caller does: a lost reply is never a reason to change the key.
    """
    while time.time() < give_up_at:
        # Any network error means "no answer yet".
        try:
            r = client.post(f"{LEDGER}/v1/payments", json=body, headers={"Idempotency-Key": key}, timeout=10)
            if r.status_code in (200, 201, 202):
                return r.json()  # Answered (maybe PENDING; recovery finishes it later).
            if r.status_code == 409:  # Same key still in progress (its first try is running).
                time.sleep(0.5)
                continue
            # 5xx = the ledger died mid-request. The key may or may not be saved: retry with the same key.
        except httpx.HTTPError:  # Connection refused or reset: the ledger is dead right now.
            pass
        time.sleep(0.5)
    raise RuntimeError(f"payment with key {key} never got an answer")


# The whole test.
def main() -> int:
    # Without the built program there is nothing to test.
    if not JAR.exists():
        print(f"missing {JAR}; build it first (see this file's header)")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    httpx.get(f"{SWITCH}/healthz", timeout=3).raise_for_status()  # The switch must be up.
    # Start the ledger.
    ledger = Ledger()
    ledger.start()
    rng = random.Random(7)  # Seeded random choices (thread timing still makes each run a little different).

    # ---- Accounts (opening deposits are simulated money).
    accounts = []
    # Open the customers.
    for i in range(ACCOUNTS):
        r = httpx.post(f"{LEDGER}/v1/accounts", json={"name": f"kill test {i}", "kind": "CUSTOMER",
                                                      "openingDepositPaise": OPENING_PAISE})
        r.raise_for_status()
        accounts.append(r.json()["id"])

    # ---- Chaos on: every outward payment gets a random fault (seeded).
    httpx.post(f"{SWITCH}/sim/admin/faults", json={"mode": "CHAOS", "count": -1, "delay_ms": 3000, "seed": 7}).raise_for_status()

    answered = 0  # Payments that got any answer so far.
    # lock protects the counter; killed tells the others that the kill has happened.
    lock = threading.Lock()
    killed = threading.Event()
    # All keys we have sent. In the end each must have made exactly one payment.
    keys: list[str] = []
    give_up_at = time.time() + 600

    # One payment by one customer.
    def one_payment(i: int) -> None:
        nonlocal answered
        key = f"kill-{uuid.uuid4()}"
        # Lists and counters are shared by many threads, so change them only under the lock.
        with lock:
            keys.append(key)
        body = {"type": "OUTWARD", "fromAccount": rng.choice(accounts), "amountPaise": rng.randint(100, 5_000),
                "payeeVpa": f"payee{i % 7}@otherbank"}
        with httpx.Client() as client:
            send_with_retry(client, key, body, give_up_at)
        with lock:
            answered += 1

    # Waits for enough answers, then pulls the plug.
    def killer() -> None:
        """Waits for KILL_AFTER answers, then kills the ledger mid-traffic and restarts it."""
        while answered < KILL_AFTER:
            time.sleep(0.05)
        ledger.kill()
        killed.set()
        time.sleep(DOWN_SECONDS)  # Dead for a while: clients and the switch keep retrying.
        # Four seconds later it starts again.
        ledger.start()

    killer_thread = threading.Thread(target=killer)
    killer_thread.start()
    inward_rrns = []
    # Many threads send payments at the same time.
    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        futures = [pool.submit(one_payment, i) for i in range(OUTWARD)]
        for i in range(INWARD):  # Inward payments arrive through the switch, during the chaos and the outage.
            # Meanwhile money also comes in from other banks.
            r = httpx.post(f"{SWITCH}/sim/admin/inward", json={"to_account": rng.choice(accounts),
                                                               "amount_paise": rng.randint(100, 5_000)})
            inward_rrns.append(r.json()["rrn"])
            time.sleep(0.1)
        for f in futures:
            f.result()  # Re-raises any client failure.
    killer_thread.join()
    assert killed.is_set()
    httpx.post(f"{SWITCH}/sim/admin/faults", json={"mode": "NONE", "count": 0}).raise_for_status()  # Calm network.

    # ---- Wait for recovery and delivery to finish everything.
    deadline = time.time() + SETTLE_TIMEOUT
    # Wait until nothing is open any more: no PENDING payment and no delivery on the way.
    with psycopg.connect(OWNER_DSN) as db:
        while True:
            pending = db.execute("SELECT count(*) FROM payments WHERE state = 'PENDING'").fetchone()[0]
            delivering = sum(1 for t in httpx.get(f"{SWITCH}/sim/admin/truth").json() if t["status"] == "DELIVERING")
            if pending == 0 and delivering == 0:
                break
            if time.time() > deadline:
                print(f"NOT SETTLED: {pending} pending, {delivering} delivering")
                break
            time.sleep(1)
        # Now compare the ledger with what the network knows.
        report = verify(db, accounts, keys, inward_rrns)
    ledger.stop()
    # Write and print the report.
    (OUT / "kill_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print("PASSED" if report["passed"] else "FAILED")
    return 0 if report["passed"] else 1


# The judge of this test.
def verify(db: psycopg.Connection, accounts: list[str], keys: list[str], inward_rrns: list[str]) -> dict:
    """Every check from the file header, using only SQL and the switch's truth."""
    truth = {t["rrn"]: t for t in httpx.get(f"{SWITCH}/sim/admin/truth").json()}
    problems: list[str] = []

    # 1. Nothing may still be waiting.
    pending = db.execute("SELECT count(*) FROM payments WHERE state = 'PENDING'").fetchone()[0]
    if pending:
        problems.append(f"{pending} payments still PENDING")
    # H4: each key we used links to at most one payment, and each was answered.
    key_rows = db.execute("SELECT count(*), count(DISTINCT payment_id) FROM idempotency_keys WHERE key = ANY(%s)",
                          (keys,)).fetchone()
    # 2. Every key made exactly one payment.
    if key_rows[0] != len(keys) or key_rows[1] != len(keys):
        problems.append(f"keys: {len(keys)} sent, {key_rows[0]} saved, {key_rows[1]} distinct payments")

    # Every network payment of THIS run's accounts agrees with the truth.
    # Changed in Phase 6 (Dec 10, 2026): this used to check the whole ledger. Since Phase 5 the
    # database can also hold settlement faults injected ON PURPOSE (the network's truth deliberately
    # disagrees for a few RRNs). Judging the whole bank, with breaks allowed to explain a
    # disagreement, is now `hawk prove`'s job (check P15). This test judges only its own traffic.
    rows = db.execute("SELECT rrn, type, state FROM payments WHERE rrn IS NOT NULL"
                      " AND (from_account = ANY(%s::uuid[]) OR to_account = ANY(%s::uuid[]))",
                      (accounts, accounts)).fetchall()
    states = {"agree": 0}
    # 3. For each RRN: did the money move for us, and did it move for the network? Both must say the same.
    for rrn, ptype, state in rows:
        t = truth.get(rrn)
        network_moved = t is not None and t["status"] == "SUCCESS"
        hawk_moved = state in ("POSTED", "REFUNDED")
        if network_moved != hawk_moved:
            problems.append(f"{ptype} {rrn}: Hawk {state}, switch {t['status'] if t else 'NOT_FOUND'}")
        else:
            states["agree"] += 1
        states[f"{ptype} {state}"] = states.get(f"{ptype} {state}", 0) + 1
    ours = {r[0] for r in rows}
    for rrn, t in truth.items():  # Money the network moved for our accounts that Hawk never recorded?
        # Skip rows of other tests.
        if t.get("payer") not in accounts and t.get("payee") not in accounts:
            continue  # Not this run's traffic (see the note above).
        if t["status"] == "SUCCESS" and rrn not in ours:
            problems.append(f"switch moved money for {rrn} but Hawk has no payment")

    # Each account's balance = what the switch's truth says (opening - outward SUCCESS + inward SUCCESS).
    for acct in accounts:
        # 4. Work out each balance from the network's truth alone, and compare it with ours.
        expected = OPENING_PAISE
        for t in truth.values():
            if t["status"] != "SUCCESS":
                continue
            if t["direction"] == "OUTWARD" and t["payer"] == acct:
                expected -= t["amount_paise"]
            if t["direction"] == "INWARD" and t["payee"] == acct:
                expected += t["amount_paise"]
        actual = db.execute("SELECT balance_paise FROM account_balances WHERE account_id = %s", (acct,)).fetchone()[0]
        if actual != expected:
            problems.append(f"account {acct}: ledger {actual} vs truth {expected}")

    # H1 and H7 over the whole ledger.
    debits, credits = db.execute(
        "SELECT coalesce(sum(amount_paise) FILTER (WHERE side='D'),0), coalesce(sum(amount_paise) FILTER (WHERE side='C'),0) FROM ledger_entries"
    ).fetchone()
    # 5. All debits equal all credits.
    if debits != credits:
        problems.append(f"H1: debits {debits} != credits {credits}")
    wrong = db.execute("""SELECT count(*) FROM account_balances b WHERE b.balance_paise <>
                          (SELECT coalesce(sum(CASE WHEN e.side='C' THEN e.amount_paise ELSE -e.amount_paise END),0)
                           FROM ledger_entries e WHERE e.account_id = b.account_id)""").fetchone()[0]
    # 6. Stored balances equal the sum of their lines.
    if wrong:
        problems.append(f"H7: {wrong} balances differ from their entries")

    # Payments recovery had to look at (the live call did not finish them): lost replies, crashes, timeouts.
    recovered = db.execute("SELECT count(*) FROM payments WHERE recovery_attempts > 0 AND state <> 'PENDING'").fetchone()[0]
    # How often did VOID save us? Good to know, not a condition.
    voids = db.execute("SELECT count(*) FROM payments WHERE failure_reason = 'VOIDED'").fetchone()[0]
    return {
        "passed": not problems,
        "outward_sent": len(keys),
        "inward_sent": len(inward_rrns),
        "network_payments_checked": len(rows),
        "finished_by_recovery_total": recovered,  # Whole ledger, all runs.
        "reversed_after_void_total": voids,  # Whole ledger, all runs.
        "by_type_and_state": states,
        "debits_equal_credits": debits == credits,
        "problems": problems[:50],  # The first 50, if any.
    }


if __name__ == "__main__":
    sys.exit(main())
