"""scenarios.py - "Break the Bank": every way we try to break Hawk X3, one function each.

What this file does: each scenario does something nasty to the RUNNING stack, then checks the
  thing that scenario is about. It returns {"passed": bool, "facts": {...}, "problems": [...]}.
  The runner (__main__.py) then calls `hawk prove` after every scenario, so on top of each
  scenario's own checks, every paisa in the whole bank is re-proved after every attack.

The scenarios (ARCHITECTURE.md section 10, in run order):
  judge_can_fail              prove's own tests: 46 hand-made corruptions + 5 on a real database
  same_payment_100_times      100 identical requests at the same instant -> exactly one payment
  opposite_transfers          A->B and B->A at the same time from many threads -> no deadlock
  switch_timeout_after_money  the network moves the money but the reply is lost -> recovery finishes it
  kill_ledger_mid_payment     hard-kill the ledger during traffic with a chaotic network -> recovery
  kill_debezium_and_kafka     hard-kill Debezium, then Kafka, during traffic -> no event lost
  consumer_dupes_and_reorder  feed the verifying consumer duplicates and out-of-order events
  settlement_faults           8 kinds of bad settlement data -> each found, none invented
  settlement_file_attacks     repeated, corrupt, cut-short, forged and LATE files -> all handled
  kill_spark_mid_batch        SIGKILL Spark at 5 points (bronze, DLQ, silver, gold) -> restart, nothing twice
  poison_event                every kind of bad Kafka message -> kept in bronze, quarantined in the DLQ
  add_schema_field            roll Flyway V8 (a new optional event field) out mid-run -> nothing breaks,
                              silver evolves, time travel still reads the old proof's data
Safe to change: the CHANGE ME numbers. More traffic = slower run, more chances to find a bug.
"""

from __future__ import annotations  # Modern type hints.

import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import psycopg

import hawk.phase4.kill_test as phase4
import hawk.phase5.recon_test as phase5
from hawk.chaos import stack  # kafka_answers / wait_for: is Kafka really back after a kill?
from hawk.phase3.kill_test import LEDGER, SWITCH, Ledger, answers, send_with_retry
from hawk.phase4 import verifier
from hawk.prove.__main__ import wait_quiet
from hawk.prove.sources import AUDIT_DSN, read_kafka_raw
from hawk.prove import checks, lakeread, sources
from hawk.lake.runner import PAUSE_FILE, checkpoint, kill, run_lake, start_lake, wait_for_pause
from hawk.prove.snapshot import Snapshot
from hawk.recon import __main__ as recon_cli
from hawk.recon import engine
from hawk.recon.fileformat import parse_file

ROOT = Path(__file__).resolve().parents[3]
TAG = "hawk.ingest-batch"  # The snapshot property bronze_job.py stamps on every commit (must match it).
QUIET_TIMEOUT = 240  # CHANGE ME: seconds allowed for recovery to finish everything after an attack.


@dataclass
# What every scenario gets: the ledger, a folder for reports, random numbers.
class Ctx:
    """What every scenario gets: the running ledger, a seeded random source and this run's folder."""
    ledger: Ledger
    out: Path
    rng: random.Random = field(default_factory=lambda: random.Random(6))  # Seeded: same choices every run.

    # Opens n accounts with money in them.
    def open_accounts(self, n: int, opening_paise: int, label: str) -> list[str]:
        """New customer accounts for one scenario, so scenarios never share balances."""
        ids = []
        for i in range(n):
            r = httpx.post(f"{LEDGER}/v1/accounts", json={"name": f"{label} {i}", "kind": "CUSTOMER",
                                                          "openingDepositPaise": opening_paise}, timeout=30)
            ids.append(r.raise_for_status().json()["id"])
        return ids


# A scenario passes when its list of problems is empty.
def outcome(problems: list[str], **facts) -> dict:
    return {"passed": not problems, "facts": facts, "problems": problems}


# The balance as the ledger's API reports it.
def balance(acct: str) -> int:
    return httpx.get(f"{LEDGER}/v1/accounts/{acct}", timeout=10).raise_for_status().json()["balancePaise"]


# A database connection that can only read.
def audit() -> psycopg.Connection:
    """Read-only login for checking results (the same one prove uses)."""
    return psycopg.connect(AUDIT_DSN)


# Tells the network simulator how to misbehave.
def set_faults(mode: str, count: int = 0, delay_ms: int = 3000, seed: int = 0) -> None:
    httpx.post(f"{SWITCH}/sim/admin/faults", json={"mode": mode, "count": count, "delay_ms": delay_ms, "seed": seed},
               timeout=10).raise_for_status()


# ---------------------------------------------------------------------------
# 0. The judge itself
# ---------------------------------------------------------------------------
def judge_can_fail(ctx: Ctx) -> dict:
    """
    Runs prove's own test suite first. If the judge cannot fail, every later PROVED means nothing.
    HAWK_REQUIRE_DB=1 turns "Postgres not running, skipped" into a failure.
    """
    env = {**os.environ, "HAWK_REQUIRE_DB": "1"}
    # Runs the tests that break the books on purpose and check that the judge notices.
    done = subprocess.run([sys.executable, "-m", "pytest", "tests/prove", "-q", "-p", "no:cacheprovider"],
                          cwd=ROOT, capture_output=True, text=True, env=env)
    last = (done.stdout.strip().splitlines() or ["(no output)"])[-1]  # e.g. "38 passed in 21.3s"
    problems = [] if done.returncode == 0 and "skipped" not in last else [f"pytest: {last}", done.stdout[-1500:]]
    return outcome(problems, pytest_summary=last)


# ---------------------------------------------------------------------------
# 1. Idempotency
# ---------------------------------------------------------------------------
def same_payment_100_times(ctx: Ctx, copies: int = 100) -> dict:  # CHANGE ME: how many identical requests.
    """The same Idempotency-Key and body, fired by 100 threads released at the same instant."""
    a, b = ctx.open_accounts(2, 100_000, "storm")
    # One key, one body, sent many times.
    key, amount = f"storm-{uuid.uuid4()}", 777
    body = {"type": "ON_US", "fromAccount": a, "toAccount": b, "amountPaise": amount}
    start_line = threading.Barrier(copies)  # Everyone waits here, then all fire together.

    # All threads wait at the start line, so that they really arrive together.
    def fire(_: int) -> dict:
        start_line.wait()
        with httpx.Client() as c:
            return send_with_retry(c, key, body, time.time() + 120)  # Retries "in progress" (409) like a real client.

    with ThreadPoolExecutor(max_workers=copies) as pool:
        answers = list(pool.map(fire, range(copies)))
    # How many different payments did the answers name? It must be one.
    ids = Counter(r["id"] for r in answers)
    # And how many did the database really make?
    with audit() as db:
        made = db.execute("SELECT count(*) FROM idempotency_keys k JOIN payments p ON p.id = k.payment_id "
                          "WHERE k.key = %s", (key,)).fetchone()[0]
    problems = []
    if len(ids) != 1:
        problems.append(f"{copies} identical requests got {len(ids)} different payment ids")
    if made != 1:
        problems.append(f"the key made {made} payments")
    # The balances show if the money moved once.
    if balance(a) != 100_000 - amount or balance(b) != 100_000 + amount:
        problems.append(f"balances {balance(a)} / {balance(b)}: money moved more (or less) than once")
    return outcome(problems, requests=copies, distinct_payment_ids=len(ids), payments_made=made,
                   sender_balance=balance(a))


# ---------------------------------------------------------------------------
# 2. Concurrency
# ---------------------------------------------------------------------------
def opposite_transfers(ctx: Ctx, payments: int = 240, threads: int = 16) -> dict:  # CHANGE ME
    """X pays Y while Y pays X, from many threads. Without the fixed lock order (Phase 2) this deadlocks."""
    x, y = ctx.open_accounts(2, 1_000_000, "opposite")
    # Postgres counts deadlocks itself. Remember the number before the test.
    with audit() as db:
        before = db.execute("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()").fetchone()[0]
    rng = random.Random(3)
    # Half of the payments go x -> y, the other half y -> x. That is the classic recipe for a deadlock.
    jobs = [(x, y) if i % 2 == 0 else (y, x) for i in range(payments)]
    amounts = [rng.randint(100, 2_000) for _ in jobs]

    # One of them.
    def pay(i: int) -> dict:
        frm, to = jobs[i]
        with httpx.Client() as c:
            return send_with_retry(c, f"opp-{uuid.uuid4()}", {"type": "ON_US", "fromAccount": frm, "toAccount": to,
                                                             "amountPaise": amounts[i]}, time.time() + 120)

    # All at once, on many threads.
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=threads) as pool:
        answers = list(pool.map(pay, range(payments)))
    seconds = time.time() - t0
    time.sleep(2)  # Postgres publishes its statistics counters with a short delay.
    with audit() as db:
        after = db.execute("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()").fetchone()[0]
    # All must be posted, no money may appear or vanish, and there must be no deadlock.
    states = Counter(r["state"] for r in answers)
    problems = []
    if states != Counter({"POSTED": payments}):
        problems.append(f"expected {payments} POSTED, got {dict(states)}")
    if balance(x) + balance(y) != 2_000_000:
        problems.append(f"X + Y = {balance(x) + balance(y)}, should still be 2,000,000: money appeared or vanished")
    if after != before:
        problems.append(f"Postgres reported {after - before} deadlocks")
    return outcome(problems, payments=payments, threads=threads, seconds=round(seconds, 1),
                   deadlocks=after - before, states=dict(states))


# ---------------------------------------------------------------------------
# 3. Unknown results
# ---------------------------------------------------------------------------
def switch_timeout_after_money(ctx: Ctx, n: int = 20) -> dict:  # CHANGE ME: how many lost replies.
    """The network moves the money, then the reply is lost. Hawk must not guess: recovery asks and finishes."""
    accounts = ctx.open_accounts(4, 500_000, "timeout")
    set_faults("ACCEPT_THEN_TIMEOUT", count=n, delay_ms=3000)  # Silent longer than Hawk's 2 s read timeout.
    # These payments succeed at the other bank, but the answer never arrives.
    first = []
    with httpx.Client() as c:
        for i in range(n):
            body = {"type": "OUTWARD", "fromAccount": accounts[i % 4], "amountPaise": 1_000 + i,
                    "payeeVpa": f"merchant{i}@otherbank"}
            first.append(send_with_retry(c, f"to-{uuid.uuid4()}", body, time.time() + 120))
    set_faults("NONE")
    # Give the recovery time to ask what happened.
    quiet = wait_quiet(QUIET_TIMEOUT)
    ids = [r["id"] for r in first]
    # Now every one must be POSTED, and the network must agree.
    with audit() as db:
        rows = db.execute("SELECT id::text, state, rrn, recovery_attempts FROM payments WHERE id::text = ANY(%s)",
                          (ids,)).fetchall()
    truth = {t["rrn"]: t["status"] for t in httpx.get(f"{SWITCH}/sim/admin/truth", timeout=30).json()}
    problems = [] if quiet else ["recovery did not finish in time"]
    for pid, state, rrn, attempts in rows:
        if state != "POSTED" or truth.get(rrn) != "SUCCESS":
            problems.append(f"payment {pid}: Hawk {state}, network {truth.get(rrn)}")
    return outcome(problems, lost_replies=n, answered_pending_first=sum(1 for r in first if r["state"] == "PENDING"),
                   finished_by_recovery=sum(1 for r in rows if r[3] > 0), final_posted=sum(1 for r in rows if r[1] == "POSTED"))


# ---------------------------------------------------------------------------
# 4. Crash recovery (Phase 3's real kill, inside the shared run)
# ---------------------------------------------------------------------------
def kill_ledger_mid_payment(ctx: Ctx, outward: int = 200, inward: int = 20, kill_after: int = 70) -> dict:  # CHANGE ME
    """Chaotic network (declines, lost requests, lost replies, late arrivals) AND a hard kill of the ledger."""
    accounts = ctx.open_accounts(12, 1_000_000, "kill")
    # A bad network the whole time, plus a crash in the middle.
    set_faults("CHAOS", count=-1, delay_ms=3000, seed=7)
    answered, lock, keys = 0, threading.Lock(), []
    give_up = time.time() + 600
    rng = random.Random(7)

    # One payment.
    def one(i: int) -> None:
        nonlocal answered
        key = f"kill-{uuid.uuid4()}"
        with lock:
            keys.append(key)
        body = {"type": "OUTWARD", "fromAccount": rng.choice(accounts), "amountPaise": rng.randint(100, 5_000),
                "payeeVpa": f"payee{i % 7}@otherbank"}
        with httpx.Client() as c:
            send_with_retry(c, key, body, give_up)
        with lock:
            answered += 1

    # Pulls the plug after enough answers.
    def killer() -> None:
        while answered < kill_after:
            time.sleep(0.05)
        ctx.ledger.kill()  # CAREFUL: a hard kill, no shutdown hooks (like pulling the plug).
        time.sleep(4)
        ctx.ledger.start()

    k = threading.Thread(target=killer)
    k.start()
    # Payments out and in, on many threads.
    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = [pool.submit(one, i) for i in range(outward)]
        for _ in range(inward):  # Inward payments arrive during the chaos and the outage.
            httpx.post(f"{SWITCH}/sim/admin/inward", json={"to_account": rng.choice(accounts),
                                                           "amount_paise": rng.randint(100, 5_000)}, timeout=10)
            time.sleep(0.1)
        for f in futures:
            f.result()
    k.join()
    set_faults("NONE")
    quiet = wait_quiet(QUIET_TIMEOUT)
    # Each key made one payment, and recovery finished all open ones.
    with audit() as db:
        made = db.execute("SELECT count(*), count(DISTINCT payment_id) FROM idempotency_keys WHERE key = ANY(%s)",
                          (keys,)).fetchone()
        recovered = db.execute("SELECT count(*) FROM payments p JOIN idempotency_keys k ON k.payment_id = p.id "
                               "WHERE k.key = ANY(%s) AND p.recovery_attempts > 0", (keys,)).fetchone()[0]
    problems = [] if quiet else ["recovery did not finish everything in time"]
    if made != (len(keys), len(keys)):
        problems.append(f"{len(keys)} keys sent, {made[0]} saved, {made[1]} distinct payments")
    return outcome(problems, outward_sent=len(keys), inward_sent=inward, ledger_starts=ctx.ledger.runs,
                   finished_by_recovery=recovered)


# ---------------------------------------------------------------------------
# 5. CDC: Debezium and Kafka die during traffic
# ---------------------------------------------------------------------------
def kill_debezium_and_kafka(ctx: Ctx, payments: int = 400, kill_connect_at: int = 100,
                            kill_kafka_at: int = 250) -> dict:  # CHANGE ME
    """Money must keep moving while the event pipeline is dead, and every event must arrive afterwards."""
    accounts = ctx.open_accounts(12, 1_000_000, "cdc")
    # Counters shared by several threads.
    answered, down, lock = 0, set(), threading.Lock()
    while_down: Counter = Counter()
    restarts: list[str] = []
    chaos_done = threading.Event()
    chaos_errors: list[str] = []  # CAREFUL: an error inside a thread is otherwise lost, and a step silently skipped.
    killed: list[str] = []  # What really was killed (a check below demands both).
    rng = random.Random(4)

    # Kills Debezium first and Kafka later, while payments go on.
    def chaos() -> None:
        try:
            for name, at in (("connect", kill_connect_at), ("kafka", kill_kafka_at)):
                while answered < at:
                    time.sleep(0.05)
                phase4.compose("kill", name)  # CAREFUL: hard kill (SIGKILL).
                down.add(name)
                killed.append(name)
                time.sleep(6)
                phase4.compose("start", name)
                if name == "kafka":  # The container starts at once; Kafka itself answers ~30 s later.
                    stack.wait_for("kafka (after the kill)", stack.kafka_answers, timeout=180)
                down.discard(name)
                phase4.heal_connector(restarts)  # An operator restarts a FAILED connector task.
        except Exception as ex:  # noqa: BLE001 - recorded, and it fails the scenario below.
            chaos_errors.append(f"the chaos thread stopped early: {ex!r}")
        finally:
            chaos_done.set()

    # Sends payments all the time.
    def worker() -> None:
        nonlocal answered
        while answered < payments or not chaos_done.is_set():
            a, b = rng.sample(accounts, 2)
            with httpx.Client() as c:
                send_with_retry(c, f"cdc-{uuid.uuid4()}", {"type": "ON_US", "fromAccount": a, "toAccount": b,
                                                          "amountPaise": rng.randint(100, 3_000)}, time.time() + 300)
            with lock:
                answered += 1
                for d in down:
                    while_down[d] += 1
            time.sleep(0.2)

    t = threading.Thread(target=chaos)
    t.start()
    with ThreadPoolExecutor(max_workers=12) as pool:
        for f in [pool.submit(worker) for _ in range(12)]:
            f.result()
    t.join()
    # Bring Debezium back if its task has failed.
    phase4.heal_connector(restarts)
    caught_up, deadline = False, time.time() + 300  # Wait until Kafka holds every outbox event.
    # Kafka must catch up with the outbox by itself.
    while time.time() < deadline and not caught_up:
        snap = Snapshot()
        try:
            sources.load_postgres(snap)
            sources.load_kafka(snap)
            caught_up = checks.p13_kafka_complete(snap).status == "PASS"
        except sources.SourceUnavailable:  # Still coming back: "not yet", not a crash. The deadline still applies.
            caught_up = False
        if not caught_up:
            time.sleep(5)
    problems = list(chaos_errors)
    if killed != ["connect", "kafka"]:
        problems.append(f"only {killed} were killed; both connect and kafka must be")
    if not caught_up:
        problems.append("Kafka did not catch up with the outbox within 300 s")
    # If nobody paid during the outage, the test proves nothing.
    for name in ("connect", "kafka"):
        if while_down[name] == 0:
            problems.append(f"no payment was answered while {name} was down (the test did not test anything)")
    return outcome(problems, payments_answered=answered, answered_while_debezium_down=while_down["connect"],
                   answered_while_kafka_down=while_down["kafka"], connector_restarts=len(restarts))


# ---------------------------------------------------------------------------
# 6. Idempotent consumers
# ---------------------------------------------------------------------------
def consumer_dupes_and_reorder(ctx: Ctx, dup_share: float = 0.10, swap_share: float = 0.15) -> dict:  # CHANGE ME
    """
    Feeds the verifying consumer (Phase 4's verifier.handle) every real event from Kafka, but:
      - 10% of messages are delivered a second time, later (what a consumer crash before commit causes)
      - 15% of neighbouring events of one account or one payment swap places (out-of-order delivery)
      - one account loses its seq-2 event completely (a real gap)
    The consumer must: store every event once, heal every swap, flag every payment that went
    backwards, and report the one real gap (and nothing else).
    """
    rng = random.Random(9)
    # All real messages from Kafka.
    raw = read_kafka_raw()
    streams: dict[str, list] = defaultdict(list)  # One ordered stream per account / payment / single event.
    seen: set[str] = set()
    # Sort them into streams: one for each account, one for each payment.
    for topic, _, _, key, value in raw:
        ev = json.loads(value)
        if ev["event_id"] in seen:
            continue  # Kafka's OWN repeats (Debezium replays after its kill) are removed, so ours are counted exactly.
        seen.add(ev["event_id"])
        if topic.endswith("entries.v1") and ev.get("account_seq") is not None:
            streams["acct:" + ev["account_id"]].append((topic, key, value, ev))
        elif topic.endswith("payments.v1"):
            streams["pay:" + ev["payment_id"]].append((topic, key, value, ev))
        else:
            streams["one:" + ev["event_id"]].append((topic, key, value, ev))  # System-account entries: no order needed.
    for s in streams.values():  # Kafka keeps each key in order; sort anyway so the swaps below are known exactly.
        s.sort(key=lambda m: m[3].get("account_seq") or m[3].get("version") or 0)

    # Swap some neighbours: "out of order".
    swaps = Counter()
    for name, s in streams.items():
        i = 1  # Never move an account's seq 1: a consumer that starts mid-stream is a different case.
        while i < len(s) - 1:
            if rng.random() < swap_share:
                s[i], s[i + 1] = s[i + 1], s[i]
                swaps[name.split(":")[0]] += 1
                i += 2  # Non-overlapping swaps, so every swap is exactly one inversion.
            else:
                i += 1
    # Take one message out of one account: "lost".
    gap_account = next(n for n, s in sorted(streams.items()) if n.startswith("acct:") and len(s) >= 4)
    lost = next(m for m in streams[gap_account] if m[3]["account_seq"] == 2)
    streams[gap_account].remove(lost)  # This event never arrives.

    # Mix the streams into one, as Kafka does with its partitions.
    order: list = []
    live = [list(s) for s in streams.values() if s]
    while live:  # Interleave the streams randomly, keeping each stream's own (possibly swapped) order.
        s = rng.choice(live)
        order.append(s.pop(0))
        if not s:
            live.remove(s)
    # Add copies: "delivered twice".
    dup_count = int(len(order) * dup_share)
    for _ in range(dup_count):  # Re-deliver a random earlier message somewhere later.
        i = rng.randrange(len(order))
        order.insert(rng.randrange(i + 1, len(order) + 1), order[i])

    # Give all of that to the real verifier code.
    path = ctx.out / "consumer-reorder.sqlite"
    path.unlink(missing_ok=True)
    v = verifier.open_db(str(path))
    for i, (topic, key, value, _) in enumerate(order):
        with v:
            verifier.handle(v, topic, 0, i, key.decode() if key else None, value)

    # Did it notice each kind of damage, and only that?
    problems = []
    unique = len({m[3]["event_id"] for m in order})
    stored = v.execute("SELECT count(*) FROM events").fetchone()[0]
    dups = v.execute("SELECT coalesce(max(n), 0) FROM counters WHERE name = 'duplicates'").fetchone()[0]
    kinds = dict(v.execute("SELECT kind, count(*) FROM problems GROUP BY kind").fetchall())
    paused = [r[0] for r in v.execute("SELECT account_id FROM accounts WHERE paused = 1")]
    gaps = v.execute("SELECT account_id, expected, got FROM gaps").fetchall()  # Swaps also pause an account briefly.
    if stored != unique:
        problems.append(f"{unique} distinct events delivered, {stored} stored")
    if dups != dup_count:
        problems.append(f"{dup_count} duplicates delivered, {dups} recognised")
    if kinds.get("OUT_OF_ORDER", 0) != swaps["pay"]:
        problems.append(f"{swaps['pay']} payment events swapped, {kinds.get('OUT_OF_ORDER', 0)} flagged as out of order")
    if set(kinds) - {"OUT_OF_ORDER"}:
        problems.append(f"unexpected consumer problems: {kinds}")
    # Exactly the account with the lost message must be paused.
    acct = gap_account.split(":", 1)[1]
    real_gap = [g for g in gaps if g[0] == acct and g[1] == 2]  # Swapped neighbours heal; this one cannot.
    if paused != [acct] or not real_gap:
        problems.append(f"expected exactly one OPEN gap (account {acct}, missing seq 2); still paused {paused}")
    with audit() as db:  # Every other account ends exactly where Postgres says it is.
        pg = {str(r[0]): r[1] for r in db.execute("SELECT account_id, last_seq FROM account_balances")}
        versions = {str(r[0]): r[1] for r in db.execute("SELECT id, version FROM payments")}
    # All other accounts must be complete.
    for a, last in v.execute("SELECT account_id, last_seq FROM accounts WHERE paused = 0"):
        if pg.get(a) != last:
            problems.append(f"account {a}: consumer at seq {last}, Postgres at {pg.get(a)}")
    for p, ver in v.execute("SELECT payment_id, last_version FROM payments"):
        if versions.get(p) != ver:
            problems.append(f"payment {p}: consumer at version {ver}, Postgres at {versions.get(p)}")
    v.close()
    return outcome(problems, kafka_messages=len(raw), kafka_own_repeats_removed=len(raw) - len(seen),
                   delivered=len(order), duplicates_injected=dup_count, duplicates_recognised=dups,
                   entry_swaps=swaps["acct"], payment_swaps=swaps["pay"], out_of_order_flagged=kinds.get("OUT_OF_ORDER", 0),
                   temporary_gaps_healed=len(gaps) - len(real_gap), open_gap=[list(g) for g in real_gap], still_paused=paused)


# ---------------------------------------------------------------------------
# 7. Reconciliation: bad settlement data
# ---------------------------------------------------------------------------
def settlement_faults(ctx: Ctx) -> dict:
    """
    Phase 5's measurement inside the shared run: 3 cycles, the first two with 2 faults of each of the
    8 kinds. Cycle 1 also settles EVERY payment the earlier scenarios made (kills, chaos, timeouts),
    so any mistake there shows up as a break that is not in the fault manifest.
    """
    accounts = ctx.open_accounts(12, 2_000_000, "recon")
    # Three settlement days, as in Phase 5.
    rng = random.Random(5)
    cycles = []
    for seed, faults in ((11, phase5.FAULTS), (12, phase5.FAULTS), (13, {})):
        phase5.traffic(accounts, rng)
        cycles.append(phase5.close_and_reconcile(faults, seed))
    # The answer key against what was found.
    manifest = httpx.get(f"{SWITCH}/sim/admin/fault-manifest", timeout=30).json()
    scores = phase5.measure(manifest)
    # precision 1 = no false alarm. recall 1 = nothing missed.
    problems = []
    for t, sc in scores["per_type"].items():
        if sc["precision"] != 1.0 or sc["recall"] != 1.0:
            problems.append(f"{t}: precision {sc['precision']}, recall {sc['recall']}")
    if scores["breaks_not_in_manifest"]:
        problems.append(f"{len(scores['breaks_not_in_manifest'])} breaks nobody injected: {scores['breaks_not_in_manifest'][:3]}")
    if scores["delayed_lines_auto_cleared"] != scores["delayed_lines_injected"]:
        problems.append("not every delayed line cleared itself")
    return outcome(problems, faults_injected=len(manifest), file_lines=[c["closed"]["lines"] for c in cycles],
                   per_type={t: f"{s['reported']}/{s['injected']}" for t, s in scores["per_type"].items()},
                   false_alarms=len(scores["breaks_not_in_manifest"]))


# Bad files, late files, and a correction by a person.
def settlement_file_attacks(ctx: Ctx) -> dict:
    """
    The file itself is attacked: imported twice, one byte changed, cut short, a correctly signed but
    DIFFERENT file for a settled cycle, and a LATE file (cycle k arrives after cycle k+1). Then one
    unexplained line is written off, twice.
    """
    problems = []
    safety = phase5.file_safety()  # Same file twice, changed byte, cut short, forged different file.
    if not (safety["same_file_twice"] == "ALREADY_IMPORTED" and "signature" in safety["HAWK_SETTLE_9001.csv"]
            and safety["HAWK_SETTLE_9002.csv"].startswith("REJECTED") and "different file" in safety["HAWK_SETTLE_9003.csv"]):
        problems.append(f"a bad file was not handled right: {safety}")

    # ---- The late file.
    accounts = ctx.open_accounts(6, 2_000_000, "late")
    # Two days, but the file of the first one arrives after the second.
    rng = random.Random(8)
    phase5.traffic(accounts, rng)
    late = httpx.post(f"{SWITCH}/sim/settlement/close", json={"seed": 21}, timeout=60).raise_for_status().json()
    phase5.traffic(accounts, rng)
    on_time = httpx.post(f"{SWITCH}/sim/settlement/close", json={"seed": 22}, timeout=60).raise_for_status().json()
    recon_cli.fetch()
    held = ctx.out / "held"  # The late file waits here, as if the network sent it hours later.
    # Hide the first file for a while.
    held.mkdir(exist_ok=True)
    late_path = recon_cli.INBOX / late["file_name"]
    late_rrns = {ln.rrn for ln in parse_file(late["file_name"], late_path.read_bytes()).lines}
    shutil.move(str(late_path), str(held / late["file_name"]))
    recon_cli.import_inbox()
    # Meanwhile its payments must be marked "late", nothing worse.
    with engine.connect() as db:
        engine.run(db)  # Cycle k+1 settles first.
        early = {r["rrn"]: (r["break_type"], r["state"]) for r in
                 db.execute("SELECT rrn, break_type, state FROM recon.breaks WHERE rrn = ANY(%s)", (list(late_rrns),))}
    # Now the late file arrives.
    shutil.move(str(held / late["file_name"]), str(recon_cli.INBOX / late["file_name"]))
    recon_cli.import_inbox()
    # All those breaks must have cleared themselves.
    with engine.connect() as db:
        engine.run(db)  # Now cycle k arrives and settles.
        after = {r["rrn"]: (r["break_type"], r["state"]) for r in
                 db.execute("SELECT rrn, break_type, state FROM recon.breaks WHERE rrn = ANY(%s)", (list(late_rrns),))}
        order = [r["cycle"] for r in db.execute("SELECT cycle FROM settlement_postings WHERE cycle IN (%s, %s) "
                                                "ORDER BY posted_at", (late["cycle"], on_time["cycle"]))]
    if any(t != "TIMING" for t, _ in early.values()):
        problems.append(f"while cycle {late['cycle']} was late its payments got the wrong break type: "
                        f"{Counter(t for t, _ in early.values())}")
    if len(early) != len(late_rrns):
        problems.append(f"{len(late_rrns)} payments waited for the late file, only {len(early)} were tracked as TIMING")
    if any(st != "AUTO_CLEARED" for _, st in after.values()):
        problems.append(f"after the late file arrived, not every break cleared: {Counter(st for _, st in after.values())}")
    if order != [on_time["cycle"], late["cycle"]]:
        problems.append(f"settlement order {order}, expected {[on_time['cycle'], late['cycle']]}")

    # One write-off, sent twice.
    adjustment = write_off_one()
    if not (adjustment.get("break_state") == "WRITTEN_OFF" and adjustment.get("retry_already_posted") is True):
        problems.append(f"write-off did not behave: {adjustment}")
    return outcome(problems, file_checks=safety, late_cycle=late["cycle"], on_time_cycle=on_time["cycle"],
                   late_payments_tracked_as_timing=len(early), late_payments_auto_cleared=sum(1 for _, s in after.values()
                                                                                               if s == "AUTO_CLEARED"),
                   settled_in_order=order, write_off=adjustment)


# Writes off one break the way a person would.
def write_off_one() -> dict:
    """
    Writes off one unexplained settlement line, then sends the same request again (it must not post twice).
      unknown OUTWARD line: we paid money we cannot explain  -> DR 5100 Recon Loss / CR 1900 Suspense
      unknown INWARD line:  we got money we cannot explain   -> DR 1900 Suspense   / CR 4100 Recon Gain
    """
    with engine.connect() as db:
        brk = db.execute("""SELECT b.rrn, i.direction, i.amount_paise FROM recon.breaks b
                            JOIN recon.settlement_items i ON i.rrn = b.rrn
                            WHERE b.break_type = 'UNKNOWN_SETTLEMENT' AND b.state = 'OPEN'
                            ORDER BY b.rrn LIMIT 1""").fetchone()
        if brk is None:
            return {"error": "no open UNKNOWN_SETTLEMENT break to write off"}
        # Which accounts: a loss (5100) or a gain (4100).
        debit, credit = ("5100", "1900") if brk["direction"] == "OUTWARD" else ("1900", "4100")
        reason = "Network confirmed this line was its own error; investigated and written off."
        # Book it, then send the same request again.
        first = engine.adjust(db, brk["rrn"], debit, credit, brk["amount_paise"], reason, written_off=True)
        retry = httpx.post(f"{LEDGER}/internal/adjustments", json={
            "reference": first["reference"], "rrn": brk["rrn"], "breakType": "UNKNOWN_SETTLEMENT", "debitCode": debit,
            "creditCode": credit, "amountPaise": brk["amount_paise"], "reason": reason}, timeout=30).raise_for_status().json()
        state = db.execute("SELECT state FROM recon.breaks WHERE rrn = %s", (brk["rrn"],)).fetchone()["state"]
    return {"rrn": brk["rrn"], "direction": brk["direction"], "amount_paise": brk["amount_paise"],
            "journal": f"DR {debit} / CR {credit}", "retry_already_posted": retry["alreadyPosted"], "break_state": state}

# ---------------------------------------------------------------------------
# 7. The bronze lakehouse (Phase 7)
# ---------------------------------------------------------------------------
CASES = ROOT / "tests" / "lake" / "contract_cases.json"  # The poison zoo both validators agree on.
SMALL_BATCHES = {"HAWK_BRONZE_MAX_OFFSETS": "150"}  # CHANGE ME: a cap on one micro-batch (a 40-payment backlog is about 120 messages: one batch).


# Sends raw messages to Kafka and returns where each one landed.
def produce(messages: list[tuple[str, bytes | None, bytes | None]]) -> list[tuple[str, int, int]]:
    """Writes raw messages straight to Kafka (as a buggy or hostile producer would) and returns
    where each one landed: (topic, partition, offset), in the same order."""
    from confluent_kafka import Producer  # Imported here: only the lake scenarios write to Kafka.
    landed: list = [None] * len(messages)
    errors: list[str] = []

    # Kafka calls this when a message is safely stored.
    def done(i: int):
        def callback(err, msg) -> None:
            if err is not None:
                errors.append(str(err))
            else:
                landed[i] = (msg.topic(), msg.partition(), msg.offset())
        return callback

    # CAREFUL: allow.auto.create.topics is a CONSUMER setting; a producer to a missing topic just errors.
    producer = Producer({"bootstrap.servers": "127.0.0.1:29092", "enable.idempotence": True})
    for i, (topic, key, value) in enumerate(messages):
        producer.produce(topic, key=key, value=value, on_delivery=done(i))
    producer.flush(30)
    if errors or None in landed:
        raise RuntimeError(f"Kafka refused test messages: {errors or 'no delivery report'}")
    return landed


# Waits until nothing new arrives any more.
def kafka_settled(seconds: float = 120) -> dict:
    """Waits until payments are finished AND Kafka's end offsets stop moving (Debezium has published
    everything). Returns the end offsets. Without this, a catch-up could miss events still on the way."""
    wait_quiet(seconds)
    deadline, last = time.time() + seconds, None
    while time.time() < deadline:
        now = _ends()
        if now == last:
            return now
        last = now
        time.sleep(3)
    return last or {}


# The newest position in each partition.
def _ends() -> dict:
    """(topic, partition) -> end offset for both topics, without reading any message."""
    from confluent_kafka import Consumer, TopicPartition
    c = Consumer({"bootstrap.servers": "127.0.0.1:29092", "group.id": f"hawk-chaos-{uuid.uuid4()}",
                  "enable.auto.commit": False})
    try:
        meta = c.list_topics(timeout=10)
        return {(t, p): c.get_watermark_offsets(TopicPartition(t, p), timeout=10)[1]
                for t in sources.TOPICS if t in meta.topics for p in meta.topics[t].partitions}
    finally:
        c.close()


# The list of broken events, shared with the tests.
def poison_cases() -> list[dict]:
    """Every bad message from the shared case file, as raw bytes."""
    import base64
    out = []
    for case in json.loads(CASES.read_text(encoding="utf-8"))["cases"]:
        if case["expect"] is None:
            continue
        if "value_b64" in case:
            raw = base64.b64decode(case["value_b64"])
        else:
            raw = None if case["value"] is None else case["value"].encode("utf-8")
        out.append({**case, "raw": raw})
    return out


BRONZE_POINTS = ("before_bronze", "after_bronze", "after_dlq")
SILVER_POINTS = ("after_silver_entries", "mid_gold")  # Phase 8.


def kill_spark_mid_batch(ctx: Ctx, payments: int = 40) -> dict:  # CHANGE ME: payments of backlog per kill.
    """
    Kill Spark (SIGKILL, like a power cut) at the five worst moments of a micro-batch, restart it,
    and check every message and every paisa lands exactly once:
      before_bronze         read from Kafka, nothing written yet           -> the restart must write the batch
      after_bronze          bronze committed, DLQ not, checkpoint not      -> the restart must NOT write bronze again
      after_dlq             both committed, checkpoint not                 -> the restart must write NOTHING again
      after_silver_entries  (Phase 8) silver entries MERGEd, payment events not, gold not
      mid_gold              (Phase 8) all silver MERGEd, one gold table rebuilt, the others not
    "checkpoint not" is the dangerous part: Spark replays the batch. Bronze is saved by its snapshot tag;
    silver by MERGE on event_id (a replay finds every event already there); gold by rebuilding whole days.
    The full proof follows in prove: P19 (bronze), P21 (silver = ledger), P22 (gold totals = ledger).
    """
    accounts = ctx.open_accounts(6, 1_000_000, "spark")
    # The same story once for every place where Spark can die.
    problems, runs = [], []
    # No catch-up needed here: Break the Bank runs one before every prove, so the lake is already current
    # and batch N below is the backlog's first batch.
    for point in BRONZE_POINTS + SILVER_POINTS:
        layer = "bronze" if point in BRONZE_POINTS else "silver"
        # 1. A backlog: two poison messages FIRST (so they sit in the first batch and the DLQ has work),
        #    then real payments, whose events Debezium publishes a moment later.
        produce([("hawk.ledger.entries.v1", b"chaos", f"not json ({point})".encode()),
                 ("hawk.ledger.payments.v1", b"chaos", b"[1, 2, 3]")])
        # New payments, so that there is work to do.
        with httpx.Client() as c:
            for _ in range(payments):
                a, b = ctx.rng.sample(accounts, 2)
                send_with_retry(c, f"spark-{uuid.uuid4()}", {"type": "ON_US", "fromAccount": a, "toAccount": b,
                                                             "amountPaise": ctx.rng.randint(100, 5_000)},
                                time.time() + 120)
        kafka_settled()
        # Remember how far the lake was.
        before = checkpoint(layer)
        # 2. Start a catch-up that stops at `point` in its first batch (of that layer), then wait for it.
        name, proc = start_lake({**SMALL_BATCHES, "HAWK_BRONZE_PAUSE": point, "HAWK_BRONZE_PAUSE_NTH": "1"})
        # The job stops at the chosen place and waits. Then we kill it.
        try:
            mark = wait_for_pause(proc)
        except Exception:
            kill(name, proc)
            raise
        batch, tag = mark["batch_id"], f"{mark['query_id']}:{mark['batch_id']}"
        # 3. Prove the moment is real BEFORE killing: Spark has planned batch N but not finished it.
        at = checkpoint(layer)
        # The checkpoint must say: started, not finished.
        if at["started"] != batch or at["finished"] >= batch:
            problems.append(f"{point}: {layer} checkpoint {at}, expected batch {batch} started and not finished")
        half = {}
        # What had been written at the moment of the kill? It depends on the place.
        if layer == "bronze":
            in_bronze = lakeread.current_summary("bronze", "events").get(TAG) == tag
            if in_bronze != (point != "before_bronze"):
                problems.append(f"{point}: batch {batch} in bronze = {in_bronze} at the moment of the kill")
            in_dlq = lakeread.current_summary("bronze", "dlq").get(TAG) == tag
            if in_dlq != (point == "after_dlq"):
                problems.append(f"{point}: batch {batch} in the DLQ = {in_dlq} at the moment of the kill")
        else:
            b = checkpoint("bronze")
            if b["finished"] != b["started"]:
                problems.append(f"{point}: bronze was not finished before silver started ({b})")
            half = half_built_lake()  # What a reader would see at the moment of the kill.
            if point == "mid_gold" and half["movement_debits"] == half["flow_debits"]:
                problems.append(f"{point}: gold was not half-rebuilt at the kill ({half}); the test hit the wrong moment")
        kill(name, proc)  # CAREFUL: SIGKILL. No shutdown hook, no chance to tidy up.
        # Start the lake again, normally.
        PAUSE_FILE.unlink(missing_ok=True)
        # 4. Restart normally. Spark must replay batch N (same offsets, same id) and finish the backlog.
        summary = run_lake(SMALL_BATCHES)
        silver = summary.get("silver") or {}
        # What must the restart have skipped, because it was already there?
        if layer == "bronze":
            want_bronze_skip = 0 if point == "before_bronze" else 1
            want_dlq_skip = 1 if point == "after_dlq" else 0
        else:
            want_bronze_skip = want_dlq_skip = 0  # Bronze had finished: its restart has nothing to redo.
            if silver.get("entries_already_there", 0) == 0:
                problems.append(f"{point}: the replay found no silver entries already there; MERGE was not exercised")
            replayed_events = silver.get("payment_events_already_there", 0)
            if (replayed_events > 0) != (point == "mid_gold"):
                problems.append(f"{point}: the replay found {replayed_events} payment events already in silver")
        if summary["replayed_batches_skipped"] != want_bronze_skip:
            problems.append(f"{point}: restart skipped {summary['replayed_batches_skipped']} bronze batches, "
                            f"expected {want_bronze_skip}")
        if summary["dlq_replays_skipped"] != want_dlq_skip:
            problems.append(f"{point}: restart skipped {summary['dlq_replays_skipped']} DLQ batches, "
                            f"expected {want_dlq_skip}")
        # In the end everything must be right, as if nothing had happened.
        if not silver.get("quality_passed", False):
            problems.append(f"{point}: the lake's own quality checks failed after the restart: "
                            f"{[q for q in silver.get('quality', []) if q['bad']]}")
        # And the batch must be finished now.
        after = checkpoint(layer)
        if after["finished"] < batch:
            problems.append(f"{point}: batch {batch} still not finished after the restart ({after})")
        runs.append({"point": point, "layer": layer, "batch": batch, "rows_in_batch": mark["rows"],
                     "checkpoint_before": before, "restart_bronze_batches": summary["batches"],
                     "bronze_skips": summary["replayed_batches_skipped"], "dlq_skips": summary["dlq_replays_skipped"],
                     "silver_entries_already_there": silver.get("entries_already_there"),
                     "silver_payment_events_already_there": silver.get("payment_events_already_there"),
                     "half_built_at_kill": half or None})
    return outcome(problems, kills=runs)


# The totals in the half-built lake.
def half_built_lake() -> dict:
    """Gold's two entry-based tables, summed, as a reader would see them right now. Between the two gold
    rebuilds of one batch they disagree; after a finished batch they must agree (quality Q09/Q10, P22)."""
    sg = lakeread.read_silver_gold()
    return {"movement_debits": sum(g.debit_paise for g in sg["gold_movement"]),
            "flow_debits": sum(g.debit_paise for g in sg["gold_flow"]),
            "silver_entries": len(sg["silver_entries"]), "silver_payment_events": len(sg["silver_payment_events"])}


# Broken messages must land in quarantine, and good ones behind them must still get through.
def poison_event(ctx: Ctx) -> dict:
    """
    Send every kind of bad message (the shared case file: not JSON, bad UTF-8, an array, a wrong
    event type, missing and broken fields...), then good traffic after it. Bronze must keep them all,
    the DLQ must hold each bad one with the right reason, and the good traffic behind them must not
    be stuck (one bad message must never block a whole topic).
    """
    cases = poison_cases()
    # Send the broken ones, then good payments.
    landed = produce([(c["topic"], b"poison", c["raw"]) for c in cases])
    accounts = ctx.open_accounts(2, 100_000, "after-poison")
    with httpx.Client() as c:
        good = [send_with_retry(c, f"after-poison-{uuid.uuid4()}", {"type": "ON_US", "fromAccount": accounts[0],
                                                                    "toAccount": accounts[1], "amountPaise": 100 + i},
                                time.time() + 120) for i in range(5)]
    kafka_settled()
    # One run of the lake.
    summary = run_lake()
    lake = lakeread.read_bronze()
    dlq = {(r.topic, r.partition, r.offset): r.reject_reason for r in lake["dlq"]}
    bronze = {(r.topic, r.partition, r.offset): r for r in lake["bronze"]}
    problems = list(lake["problems"])
    wrong = []
    # Each broken message: is it in quarantine, with the right reason?
    for case, where in zip(cases, landed):
        got = dlq.get(where)
        if got != case["expect"]:
            wrong.append(f"{case['name']}: DLQ says {got!r}, expected {case['expect']!r}")
        row = bronze.get(where)
        if row is None or row.valid or row.reject_reason != case["expect"]:
            wrong.append(f"{case['name']}: bronze row {row}")
    problems += wrong
    # Nothing may be stuck behind the poison: the last message of every partition (the good payments'
    # events came last) must be in bronze.
    stuck = [f"{t}[{p}] end {end}" for (t, p), end in _ends().items() if end and (t, p, end - 1) not in bronze]
    # Nothing may be stuck behind them.
    if stuck:
        problems.append(f"bronze is behind Kafka after the poison: {stuck}")
    if summary["poison"] < len(cases):
        problems.append(f"the catch-up counted {summary['poison']} poison messages, sent {len(cases)}")
    return outcome(problems, poison_sent=len(cases), reasons=dict(Counter(c["expect"].split(":")[0] for c in cases)),
                   catch_up_messages=summary["messages"], catch_up_poison=summary["poison"],
                   good_payments_after=len(good), good_payments_posted=sum(g["state"] == "POSTED" for g in good))


# ---------------------------------------------------------------------------
# 8. Silver, gold and schema evolution (Phase 8)
# ---------------------------------------------------------------------------
def flyway_version() -> str:
    """The highest migration Flyway has applied to the ledger database."""
    with audit() as db:
        return db.execute("SELECT version FROM flyway_schema_history WHERE success AND version IS NOT NULL "
                          "ORDER BY installed_rank DESC LIMIT 1").fetchone()[0]


def add_schema_field(ctx: Ctx, payments: int = 30) -> dict:  # CHANGE ME: payments before and after the change.
    """
    Roll a schema change out to the RUNNING bank, the way a real deployment does: the ledger runs V7
    (events without "currency"), traffic flows, then the ledger restarts on the new version and Flyway
    applies V8 (every new event carries currency "INR"). Old and new events now share the same topics.
    Checks: no event becomes poison; silver adds the currency column itself (Iceberg schema evolution,
    no rewrite) and fills it only for new events; the quality checks pass; and an Iceberg TIME TRAVEL
    read of the snapshots the "before" proof saw gives exactly that proof's gold totals, with the old
    schema (no currency column). prove after the scenario then checks every row and total (P21, P22).
    """
    from hawk.lake.__main__ import timetravel  # The same command a person would run.
    from hawk.prove.__main__ import prove

    # Change the event format while the bank is running.
    problems: list[str] = []
    start_version = flyway_version()
    if start_version != stack.START_AT:
        problems.append(f"the bank should run V{stack.START_AT} before the change, it runs V{start_version} "
                        "(run the full Break the Bank, which wipes first)")
    accounts = ctx.open_accounts(4, 1_000_000, "schema")

    # A few payments with a recognisable name.
    def traffic(label: str) -> list[str]:
        with httpx.Client() as c:
            return [send_with_retry(c, f"{label}-{uuid.uuid4()}", {
                "type": "ON_US", "fromAccount": a, "toAccount": b, "amountPaise": ctx.rng.randint(100, 9_000)},
                time.time() + 120)["id"] for a, b in (ctx.rng.sample(accounts, 2) for _ in range(payments))]

    # Before: old format.
    old_payments = traffic("schema-old")
    kafka_settled()
    first = run_lake()
    # 1. The "before" proof: its report holds every lake snapshot id it read.
    code, before = prove(quiet_seconds=60, label="add_schema_field: before V8")
    # Keep the judge's report from before. We need it for time travel.
    before_path = ctx.out / "prove-before-v8.json"
    before_path.write_text(json.dumps(before, indent=2, default=str))
    if code != 0:
        problems.append(f"prove before the change did not pass (exit {code})")
    cols_before = before.get("picture", {}).get("silver_entries_columns", [])
    # 2. The rolling upgrade: stop the ledger, start it capped at V8. Flyway applies V8.
    ctx.ledger.stop()
    deadline = time.time() + 30
    while answers() and time.time() < deadline:  # The old ledger must let go of its port first.
        time.sleep(0.5)
    # Exactly V8, not "the newest": later migrations (V9, Phase 12) are not what this scenario tests.
    ctx.ledger.extra_args = [a for a in ctx.ledger.extra_args if not a.startswith("--spring.flyway.target")]
    # Restart the ledger with the new version V8, which adds "currency".
    ctx.ledger.extra_args.append("--spring.flyway.target=8")
    ctx.ledger.start()
    if flyway_version() != "8":
        problems.append(f"after the restart Flyway is at V{flyway_version()}, expected V8")
    # After: new format.
    new_payments = traffic("schema-new")
    kafka_settled()
    second = run_lake()
    # 3. What the change did to each layer.
    with audit() as db:
        rows = db.execute("SELECT aggregateid, payload->>'currency', payload->>'payment_id' FROM outbox").fetchall()
    # Which currency does each payment's event carry?
    cur_of = {}
    for agg, cur, pid in rows:
        cur_of.setdefault(pid or agg, set()).add(cur)
    if any(cur_of.get(p) != {None} for p in old_payments):
        problems.append("events written before V8 carry a currency")
    if any(cur_of.get(p) != {"INR"} for p in new_payments):
        problems.append("events written after V8 do not all carry currency INR")
    if second.get("poison", 0) != 0:
        problems.append(f"{second['poison']} messages became poison after the change (an optional field must not)")
    # The lake must have added the new column by itself.
    added = (second.get("silver") or {}).get("columns_added", [])
    if "currency" in cols_before:
        problems.append("silver already had a currency column before V8 (the test proves nothing)")
    elif "hawk.silver.entries.currency" not in added or "hawk.silver.payment_events.currency" not in added:
        problems.append(f"silver did not add the currency columns itself (added: {added})")
    sg = lakeread.read_silver_gold()
    # Old rows stay empty, new rows say INR.
    by_payment = Counter((r.payment_id, r.currency) for r in sg["silver_entries"])
    if any(by_payment[(p, None)] == 0 or by_payment[(p, "INR")] for p in old_payments):
        problems.append("silver: an old payment's entries are not all currency NULL")
    if any(by_payment[(p, "INR")] == 0 or by_payment[(p, None)] for p in new_payments):
        problems.append("silver: a new payment's entries are not all currency INR")
    for run_summary, when in ((first, "before"), (second, "after")):
        if not (run_summary.get("silver") or {}).get("quality_passed", False):
            problems.append(f"the lake's own quality checks failed {when} the change")
    # 4. Time travel: the "before" proof can still be re-read exactly, old schema and all.
    import contextlib
    import io
    # Time travel: read the lake as it was before the change.
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        tt = timetravel(before_path)
    if tt != 0:
        problems.append("time travel to the before-V8 snapshots did not give the before-V8 gold totals:\n"
                        + out.getvalue())
    old_cols = lakeread.read_silver_gold(before["picture"]["lake_snapshot_ids"])["columns"]["silver.entries"]
    if "currency" in old_cols:
        problems.append("the before-V8 silver snapshot shows a currency column (time travel read the wrong schema)")
    return outcome(problems, flyway_before=start_version, flyway_after=flyway_version(),
                   old_payments=len(old_payments), new_payments=len(new_payments), columns_added=added,
                   silver_entries_with_currency=sum(1 for r in sg["silver_entries"] if r.currency),
                   silver_entries_without=sum(1 for r in sg["silver_entries"] if r.currency is None),
                   time_travel=out.getvalue().strip().splitlines()[-1] if out.getvalue().strip() else None)


SCENARIOS = [judge_can_fail, same_payment_100_times, opposite_transfers, switch_timeout_after_money,
             kill_ledger_mid_payment, kill_debezium_and_kafka, consumer_dupes_and_reorder, settlement_faults,
             settlement_file_attacks, kill_spark_mid_batch, poison_event, add_schema_field]
NOT_BUILT: list[tuple[str, str]] = []  # Every scenario of ARCHITECTURE.md section 10 exists since Phase 8.
