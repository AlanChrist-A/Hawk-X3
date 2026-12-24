"""bank.py - runs a small living bank: customers, honest traffic, a mule ring and things that break (Phase 12).

What this file does: starts the real ledger and the real risk worker, opens accounts, sends payments over the
  real API, and offers one method per Control Room button (attack, kill the worker, kill the ledger ...).
Who uses it: app.py (the buttons) and drill.py (the same buttons, pressed by a script).
Where the customers' past comes from: the ledger opened today, so every customer would look brand new to the
  risk model. warm_up() borrows 45 days of SIMULATED history (simulate.py), moves it so that it ends now, and
  hands it to the worker in a file. The ledger itself never sees that history. CAREFUL: say so when you demo it.
Safe to change: the CHANGE ME numbers.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter, deque
from pathlib import Path

import httpx

import hawk.phase3.kill_test as phase3
import hawk.phase5.recon_test as phase5
from hawk.chaos import stack
from hawk.phase3.kill_test import LEDGER, SWITCH
from hawk.risk.dataset import locked_world
from hawk.risk.simulate import DAY, HOUR, START, World

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "data" / "live"
PEOPLE, SHOPS, RING = 40, 5, 3  # CHANGE ME: customers and shops in the bank, and mules in the ring.
RATE = 3.0  # CHANGE ME: honest payments per second at the start. The page can change it (bank.rate).
DEMO_DAY = 44  # The simulated past ends on this day: after the training days, before the test days.
RUPEES = 100
REVIEW_S = 20  # CHANGE ME: how long a stopped account waits for the simulated reviewer.
TROUBLE = {"CHAOS": "lose, delay or refuse", "DROP": "lose", "LATE": "delay", "DECLINE": "refuse",  # The switch's fault modes, in words.
           "ACCEPT_THEN_TIMEOUT": "accept but not confirm"}


def warm_up(world: World, now: float) -> tuple[dict, list[str], list[str], list[str]]:
    """({accounts, payments} ending at `now`, customers, shops, future mules), all honest so far."""
    cut = START + DEMO_DAY * DAY + (now - START) % DAY  # Same time of day as now, so "it is 3 a.m." stays true.
    shift = now - cut
    guilty = {m for a in world.attacks for m in a.mules}
    past = [p for p in world.payments if p.ts < cut]
    busy = Counter(a for p in past for a in (p.src, p.dst) if a)
    clean = [a for a in world.accounts.values() if a.kind == "CUSTOMER" and a.id not in guilty and a.opened < cut]
    # Mule rings like young accounts with little history; everyone else is an ordinary active customer.
    mules = [a.id for a in clean if a.opened > cut - 40 * DAY and busy[a.id] >= 3][:RING]
    people = [a.id for a in clean if a.opened < START and 30 <= busy[a.id] <= 120][:PEOPLE]
    shops = [a for a in world.accounts if a[0] == "M"][:SHOPS]
    ours = {*mules, *people, *shops}
    keep = [p for p in past if p.ts > cut - 3 * DAY or p.src in ours or p.dst in ours]  # Full past for ours; 3 days of the rest, for the graph.
    named = ours | {a for p in keep for a in (p.src, p.dst) if a}
    # p.id - 10 million: never clashes with the numbers the worker gives to live payments.
    return ({"accounts": [[a.id, a.kind, a.opened + shift] for a in world.accounts.values() if a.id in named],
             "payments": [[p.id - 10_000_000, p.ts + shift, *p[2:]] for p in keep]}, people, shops, mules)


class Bank:
    def __init__(self) -> None:
        self.rng = random.Random(12)
        self.ledger = phase3.Ledger()
        self.worker: subprocess.Popen | None = None
        self.http = httpx.Client(timeout=10)
        self.names: dict[str, str] = {}  # account id -> the name shown on screen.
        self.people: list[str] = []
        self.shops: list[str] = []
        self.mules: list[str] = []
        self.sent = Counter()  # Answers by state, plus "unanswered".
        self.latency: deque[float] = deque(maxlen=300)  # Milliseconds of the newest on-us payments.
        self.events: deque[dict] = deque(maxlen=40)  # What happened, for the screen's timeline.
        self.traffic_on = threading.Event()
        self.rate = RATE
        self.stopping = False
        self.busy = threading.Lock()  # One big action at a time.
        self.proof: dict | None = None

    def say(self, text: str, kind: str = "info") -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {text}", flush=True)
        self.events.append({"at": time.time(), "text": text, "kind": kind})

    # ---- Start and stop.
    def open(self, fresh: bool) -> None:
        OUT.mkdir(parents=True, exist_ok=True)
        if fresh:
            stack.reset()  # CAREFUL: wipes Hawk's local test data (only Hawk's own volumes).
        stack.build_jar()
        phase3.OUT = stack.phase4.OUT = OUT
        self.ledger.start()
        stack.phase4.register_connector()
        past, people, shops, mules = warm_up(locked_world(), time.time())
        rename = {}
        for sims, target, label, kind in ((people, self.people, "Customer", "CUSTOMER"), (shops, self.shops, "Shop", "MERCHANT"),
                                          (mules, self.mules, "Mule", "CUSTOMER")):
            for i, sim in enumerate(sims, 1):
                r = self.http.post(f"{LEDGER}/v1/accounts", json={
                    "name": f"{label} {i}", "kind": kind, "openingDepositPaise": 0 if label == "Mule" else 500_000 * RUPEES})
                rename[sim] = r.raise_for_status().json()["id"]
                self.names[rename[sim]] = f"{label} {i}"
                target.append(rename[sim])
        for a in past["accounts"]:
            a[0] = rename.get(a[0], a[0])
        for p in past["payments"]:
            p[3], p[4] = rename.get(p[3], p[3]), rename.get(p[4], p[4])
        (OUT / "warmup.json").write_text(json.dumps(past))
        self.friends = {a: self.rng.sample(self.people, 4) for a in self.people}
        threading.Thread(target=self.traffic, daemon=True).start()
        self.say(f"The bank is open: {len(self.people)} customers, {len(self.shops)} shops")

    def close(self) -> None:
        self.stopping = True
        if self.worker:
            phase3.kill_tree(self.worker)
        self.ledger.stop()

    def start_worker(self) -> None:
        log = open(OUT / "worker.log", "a", encoding="utf-8")
        self.worker = subprocess.Popen([sys.executable, "-m", "hawk.risk.worker"], stdout=log, stderr=subprocess.STDOUT,
                                       cwd=ROOT, env=os.environ | {"HAWK_RISK_WARMUP": str(OUT / "warmup.json"), "PYTHONUTF8": "1"})
        self.say("Risk worker started")

    def review(self) -> None:
        """A simulated fraud reviewer: looks at every stopped account after REVIEW_S seconds and clears the honest ones.

        Why it exists (measured Dec 23, 2026): this demo squeezes days of shopping into minutes, 60 to 90 payments an hour per
        customer. The model never saw honest people like that, and stopped 32 of 40 within half an hour.
        CAREFUL: the reviewer knows who the mules are, because we made them. A real reviewer has to find out. Not used in the drill.
        """
        import psycopg

        from hawk.prove.sources import AUDIT_DSN

        while not self.stopping:
            time.sleep(5)
            try:
                with psycopg.connect(AUDIT_DSN, connect_timeout=3) as db:
                    waiting = db.execute("""SELECT account_id::text FROM risk.alerts WHERE blocked_at < now() - make_interval(secs => %s)
                                            AND cleared_at IS NULL""", (REVIEW_S,)).fetchall()
                for (account,) in waiting:
                    if account in self.names and account not in self.mules:
                        self.clear(account, "the reviewer")
            except (psycopg.Error, httpx.HTTPError) as ex:  # The ledger or database is down: try again next round.
                print(f"reviewer: {ex!r}", flush=True)

    # ---- Payments.
    def pay(self, src: str | None, dst: str | None, rupees: float) -> str:
        """One payment through the real API. Returns its state. src None = from another bank, dst None = to another bank."""
        paise = max(100, int(rupees * RUPEES))
        if src is None:
            self.http.post(f"{SWITCH}/sim/admin/inward", json={"to_account": dst, "amount_paise": paise}).raise_for_status()
            return "INWARD"  # The switch delivers it to the ledger.
        body = {"type": "ON_US", "fromAccount": src, "toAccount": dst, "amountPaise": paise} if dst else \
               {"type": "OUTWARD", "fromAccount": src, "payeeVpa": f"payee{self.rng.randint(1, 9)}@otherbank", "amountPaise": paise}
        key = f"live-{uuid.uuid4()}"
        for _ in range(60):  # Same key every time: a retry can never pay twice.
            t = time.perf_counter()
            try:
                r = self.http.post(f"{LEDGER}/v1/payments", json=body, headers={"Idempotency-Key": key})
                if r.status_code < 300:
                    if dst:
                        self.latency.append((time.perf_counter() - t) * 1000)
                    self.sent[r.json()["state"]] += 1
                    return r.json()["state"]
            except httpx.HTTPError:
                pass  # The ledger is down right now.
            if self.stopping:
                break
            time.sleep(1)
        self.sent["unanswered"] += 1
        return "UNANSWERED"

    def traffic(self) -> None:
        """Honest life, on one thread: shopping, friends, other banks."""
        while not self.stopping:
            self.traffic_on.wait()
            src, r = self.rng.choice(self.people), self.rng.random()
            try:
                if r < 0.55:
                    self.pay(src, self.rng.choice(self.shops), self.rng.lognormvariate(5.4, 0.8))
                elif r < 0.75:
                    self.pay(src, self.rng.choice(self.friends[src]), self.rng.lognormvariate(6.2, 0.8))
                elif r < 0.9:
                    self.pay(src, None, self.rng.lognormvariate(6.5, 0.8))
                else:
                    self.pay(None, src, self.rng.lognormvariate(6.8, 0.8))
            except httpx.HTTPError as ex:  # The switch did not take an inward payment: nothing moved, carry on.
                print(f"traffic: {ex!r}", flush=True)
            time.sleep(self.rng.expovariate(self.rate))

    # ---- The buttons.
    def attack(self, victims: int = 11, rupees: float = 6_000) -> dict:
        """Victims pay mule 1; the money hops mule 1 -> mule 2 -> mule 3 -> another bank. `rupees` = average per victim."""
        with self.busy:
            self.say("Mule attack: victims start paying Mule 1", "bad")
            stolen = 0.0
            ours = round(victims * 7 / 11)  # The rest are victims at other banks.
            for victim in [*self.rng.sample(self.people, ours), *[None] * (victims - ours)]:
                amount = self.rng.uniform(0.5, 1.5) * rupees
                stolen += amount
                self.pay(victim, self.mules[0], amount)
                time.sleep(0.5)
            time.sleep(3)  # Let the inward ones land.
            hops, carried = [], stolen * 0.9
            for src, dst in zip(self.mules, [*self.mules[1:], None]):
                state = self.pay(src, dst, carried)
                hops.append({"from": self.names[src], "to": self.names.get(dst, "another bank"), "state": state})
                self.say(f"{self.names[src]} sends Rs {carried:,.0f} to {self.names.get(dst, 'another bank')}: "
                         + ("BLOCKED" if state == "FAILED" else state), "good" if state == "FAILED" else "bad")
                carried *= 0.95
                time.sleep(2)
            return {"stolen_rupees": round(stolen), "hops": hops}

    def kill_worker(self, seconds: float = 15) -> None:
        with self.busy:
            phase3.kill_tree(self.worker)
            self.say("Risk worker KILLED. Payments must continue", "bad")
            time.sleep(seconds)
            self.start_worker()

    def kill_ledger(self, seconds: float = 4) -> None:
        with self.busy:
            self.ledger.kill()
            self.say("Ledger KILLED in the middle of traffic", "bad")
            time.sleep(seconds)
            self.ledger.start()
            self.say("Ledger is back. Clients retried with the same keys", "good")

    def bad_network(self, payments: int = 15, mode: str = "CHAOS") -> None:
        self.http.post(f"{SWITCH}/sim/admin/faults", json={"mode": mode, "count": payments, "delay_ms": 3000}).raise_for_status()
        self.say(f"The network will {TROUBLE[mode]} the next {payments} payments to other banks", "bad")

    def same_payment_100_times(self, copies: int = 100, rupees: float = 42) -> dict:
        """100 identical requests at once must move the money once."""
        from concurrent.futures import ThreadPoolExecutor

        src, dst = self.people[0], self.people[1]
        key, body = f"live-{uuid.uuid4()}", {"type": "ON_US", "fromAccount": src, "toAccount": dst, "amountPaise": int(rupees * RUPEES)}
        with ThreadPoolExecutor(20) as pool:
            ids = set(pool.map(lambda _: phase3.send_with_retry(self.http, key, body, time.time() + 60)["id"], range(copies)))
        self.say(f"The same payment sent {copies} times: {len(ids)} payment made", "good" if len(ids) == 1 else "bad")
        return {"payments_made": len(ids)}

    def settle(self, drop: int = 1, amount: int = 1, duplicate: int = 1, unknown: int = 1) -> None:
        """One settlement day with planted mistakes; reconciliation must find each of them."""
        with self.busy:
            planted = {"drop": drop, "amount": amount, "duplicate": duplicate, "unknown": unknown}
            phase5.close_and_reconcile(planted, seed=int(time.time()) % 1000)
            self.say(f"Settlement file checked: {sum(planted.values())} mistakes were planted in it", "info")

    def pay_once(self, to: str = "customer", rupees: float = 500) -> None:
        """The visitor's own payment, from Customer 1."""
        dst = {"customer": self.people[1], "shop": self.shops[0], "bank": None}[to]
        state = self.pay(self.people[0], dst, rupees)
        self.say(f"Your payment of Rs {rupees:,.0f} from Customer 1: {state.lower()}", "bad" if state in ("FAILED", "UNANSWERED") else "good")

    def prove(self, with_lake: bool = False) -> dict:
        """The final judge. Traffic pauses, because a moving bank cannot be photographed."""
        from hawk.lake.runner import run_lake
        from hawk.prove.__main__ import prove

        with self.busy:
            flowing = self.traffic_on.is_set()
            self.traffic_on.clear()
            self.say("Traffic paused. hawk prove is checking every paisa")
            code, report = prove(set() if with_lake else {"lake"}, 120, "live", run_lake if with_lake else None)
            self.proof = {"at": time.time(), "passed": code == 0, "error": report.get("error"), "checks": [
                {k: c[k] for k in ("id", "title", "status")} for c in report.get("checks", [])]}
            (OUT / "prove.json").write_text(json.dumps(report, indent=2, default=str))
            passed = sum(c["status"] == "PASS" for c in self.proof["checks"])
            self.say(f"hawk prove: {passed} of {len(self.proof['checks'])} checks passed", "good" if code == 0 else "bad")
            if flowing:
                self.traffic_on.set()
            return self.proof

    def clear(self, account: str, by: str = "a person") -> None:
        """A person decided this customer is fine: allow outgoing payments again."""
        import psycopg

        from hawk.risk.worker import DSN

        self.http.post(f"{LEDGER}/internal/risk/debit-block", json={"accountId": account, "blocked": False}).raise_for_status()
        with psycopg.connect(DSN) as db:
            db.execute("UPDATE risk.alerts SET cleared_at = now() WHERE account_id = %s AND cleared_at IS NULL", (account,))
        self.say(f"{self.names.get(account, account)} cleared by {by} and unblocked", "good")
