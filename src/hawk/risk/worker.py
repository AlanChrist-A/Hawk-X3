"""worker.py - the Risk Worker: reads the bank's payment events and flags money mules, live (Phase 12).

What this file does, for every POSTED payment on the Kafka topic hawk.ledger.payments.v1:
  1. adds it to the history of both accounts,
  2. scores each customer with the SAME features.py / graph.py / model used in training,
  3. at or above the alarm level: saves an alert with its top 3 reasons, then asks the ledger to block
     outgoing payments of that account (reversible; it can never move money).
CAREFUL: the ledger does not know this worker exists. If the worker dies, payments continue; when it comes
  back it reads the topic again from the start and catches up (the drill in hawk.live proves it).
Why a replay is safe: one alert per account per India day (primary key), and a block already done or
  cleared by a person is never repeated.
shortcut: it replays the WHOLE topic at every start and keeps all history in memory. Fine for millions of
  events on one machine; beyond that, save the histories (a feature store) and commit Kafka offsets.
Run: uv run --group risk python -m hawk.risk.worker      (hawk live starts it for you)
Settings (environment): RISK_DB_DSN, HAWK_RISK_BLOCK=0 to only alert, HAWK_RISK_WARMUP=<file from hawk.live>.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

import httpx
import lightgbm as lgb
import numpy as np
import psycopg
from confluent_kafka import OFFSET_BEGINNING, Consumer, KafkaException, TopicPartition

from hawk.risk.dataset import CACHE
from hawk.risk.features import History, features
from hawk.risk.graph import NAMES, WINDOW, snapshot
from hawk.risk.model import explain
from hawk.risk.simulate import Account, Payment

TOPIC = "hawk.ledger.payments.v1"
KAFKA = os.environ.get("KAFKA_BOOTSTRAP", "127.0.0.1:29092")
LEDGER = os.environ.get("LEDGER_URL", "http://127.0.0.1:8080")
# CAREFUL: local-only practice password (V9 creates this login; it can write alerts and nothing else).
DSN = os.environ.get("RISK_DB_DSN", "postgresql://hawk_risk:risk_local_only@127.0.0.1:5442/ledger")
SNAPSHOT_SECONDS = 30  # CHANGE ME: rebuild the money graph this often. Training used hourly; fresher only helps.
ALONE = (0, 0, 0, 1, 1, 0.0, 0.0)  # Graph numbers of an account nobody has dealt with yet.


def to_payment(event: dict, number: int) -> Payment | None:
    """A payment.state.changed event as the Payment the feature code knows; None unless money was posted."""
    if event.get("event_type") != "payment.state.changed" or event.get("to_state") != "POSTED":
        return None
    ts = datetime.fromisoformat(event["occurred_at"].replace("Z", "+00:00")).timestamp()
    return Payment(number, ts, event["payment_type"], event.get("from_account"), event.get("to_account"), event["amount_paise"])


class Scorer:
    """Everything except Kafka, Postgres and HTTP, so it can be tested without them."""

    def __init__(self, model: lgb.Booster, level: float) -> None:
        self.model, self.level = model, level
        self.accounts: dict[str, Account] = {}
        self.books: dict[str, History] = {}
        self.recent: list[Payment] = []  # For the graph: the last 3 days.
        self.graph: dict[str, tuple] = {}
        self.graph_at = 0.0

    def remember(self, p: Payment) -> list[str]:
        """Adds one payment to the books; returns the customers it touched."""
        mine = [a for a in (p.src, p.dst) if a in self.accounts and self.accounts[a].kind == "CUSTOMER"]
        for a in mine:
            self.books.setdefault(a, History(self.accounts[a].opened)).add(p, a)
        self.recent.append(p)
        return mine

    def refresh_graph(self, now: float) -> None:
        self.recent = [p for p in self.recent if p.ts >= now - WINDOW]
        self.graph = snapshot(self.recent, {a.id for a in self.accounts.values() if a.kind == "CUSTOMER"})
        self.graph_at = time.time()

    def score(self, payments: list[Payment]) -> list[tuple[str, Payment, float, list[str]]]:
        """[(account, payment, score, reasons)] for every row at or above the alarm level."""
        rows, who = [], []
        for p in sorted(payments, key=lambda p: p.ts):
            for a in self.remember(p):
                rows.append((*features(self.books[a], self.accounts[a], p.ts).values(), *self.graph.get(a, ALONE)))
                who.append((a, p))
        if not rows:
            return []
        X = np.array(rows, dtype=np.float32)[:, : self.model.num_feature()]  # The plain model has no graph columns.
        scores = self.model.predict(X)
        return [(*who[i], float(scores[i]), explain(self.model, X[i])) for i in np.flatnonzero(scores >= self.level)]


def load_scorer() -> Scorer:
    report = json.loads((CACHE / "compare.json").read_text())
    s = Scorer(lgb.Booster(model_file=str(CACHE / "model.txt")), report["alarm_level"])
    assert s.model.feature_name()[-len(NAMES):] == NAMES or s.model.num_feature() == 21
    warmup = os.environ.get("HAWK_RISK_WARMUP")
    if warmup:  # The demo bank opened today, so its customers would all look brand new. This file is their (simulated) past.
        past = json.loads(Path(warmup).read_text())
        s.accounts = {a[0]: Account(*a) for a in past["accounts"]}
        for p in past["payments"]:
            s.remember(Payment(*p))
    return s


def lag(consumer: Consumer) -> int | None:
    """How many messages are still waiting. None = Kafka was too slow to say.
    CAREFUL: this is only a number for the screen, so it must never stop the worker. It did, under load
    (Dec 22, 2026): payments carried on, but nobody was watching for mules."""
    try:
        return sum(consumer.get_watermark_offsets(tp, timeout=5)[1] - max(tp.offset, 0) for tp in consumer.position(consumer.assignment()))
    except KafkaException as ex:
        print(f"Kafka is slow, lag unknown: {ex}", flush=True)
        return None


def main() -> None:
    s = load_scorer()
    block = os.environ.get("HAWK_RISK_BLOCK", "1") == "1"
    db = psycopg.connect(DSN, autocommit=True)
    consumer = Consumer({"bootstrap.servers": KAFKA, "group.id": "hawk-risk", "enable.auto.commit": False})
    # CAREFUL: Debezium creates the topic with the bank's first payment. Starting without it would mean listening
    # to nothing, forever, while looking healthy (met Dec 22, 2026).
    parts = None
    while not parts:
        try:
            parts = consumer.list_topics(TOPIC, timeout=20).topics[TOPIC].partitions
        except KafkaException as ex:  # Kafka is starting or busy: keep asking.
            print(f"waiting for Kafka: {ex}", flush=True)
        time.sleep(1)
    consumer.assign([TopicPartition(TOPIC, n, OFFSET_BEGINNING) for n in parts])
    seen: set[str] = set()  # Kafka may deliver twice; a payment counts once.
    print(f"risk worker up: {len(parts)} partitions, {len(s.books)} known histories, alarm level {s.level:.4f}", flush=True)
    beat = 0.0
    while True:
        batch = []
        for m in consumer.consume(500, timeout=0.5):
            if m.error() or m.value() is None:
                continue
            try:
                event = json.loads(m.value())
                p = to_payment(event, len(seen))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue  # A poison message. The lake keeps those for people to look at; scoring just skips it.
            if p and event["payment_id"] not in seen:
                seen.add(event["payment_id"])
                batch.append((event["payment_id"], p))
        unknown = list({a for _, p in batch for a in (p.src, p.dst) if a and a not in s.accounts})
        if unknown:
            for i, kind, opened in db.execute("SELECT id::text, kind, created_at FROM accounts WHERE id = ANY(%s::uuid[])", (unknown,)):
                s.accounts[i] = Account(i, kind, opened.timestamp())
        if batch and time.time() - s.graph_at > SNAPSHOT_SECONDS:
            s.refresh_graph(batch[-1][1].ts)
        ids = {p.id: payment_id for payment_id, p in batch}
        for account, p, score, reasons in s.score([p for _, p in batch]):
            db.execute("""INSERT INTO risk.alerts (account_id, day, payment_id, payment_at, score, reasons)
                          VALUES (%s, (to_timestamp(%s) AT TIME ZONE 'Asia/Kolkata')::date, %s, to_timestamp(%s), %s, %s)
                          ON CONFLICT (account_id, day) DO NOTHING""", (account, p.ts, ids[p.id], p.ts, score, reasons))
        if block:
            block_new_alerts(db)
        if time.time() - beat > 2:
            # An unknown lag keeps the last known number.
            db.execute("UPDATE risk.worker SET beat_at = now(), scored = %s, behind = coalesce(%s::int, behind)", (len(seen), lag(consumer)))
            beat = time.time()


def block_new_alerts(db: psycopg.Connection) -> None:
    """Blocks every alerted account not yet blocked and not cleared by a person. If the ledger is down, the next round retries."""
    for account, day in db.execute("SELECT account_id, day FROM risk.alerts WHERE blocked_at IS NULL AND cleared_at IS NULL").fetchall():
        try:
            httpx.post(f"{LEDGER}/internal/risk/debit-block", json={"accountId": str(account), "blocked": True}, timeout=5).raise_for_status()
        except httpx.HTTPError as ex:
            print(f"could not block {account}, will retry: {ex}", flush=True)
            return
        db.execute("UPDATE risk.alerts SET blocked_at = now() WHERE account_id = %s AND day = %s", (account, day))


if __name__ == "__main__":
    main()
