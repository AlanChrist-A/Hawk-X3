"""test_live.py - the live bank's risky parts, without Docker (Phase 12).

Run: uv run --group risk pytest tests/live -q
"""

import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from hawk.live import app, frame
from hawk.live.bank import DEMO_DAY, warm_up
from hawk.risk.features import History, features
from hawk.risk.simulate import DAY, START, Account, simulate
from hawk.risk.worker import Scorer, to_payment

# One example event, as it comes from Kafka.
EVENT = {"event_type": "payment.state.changed", "to_state": "POSTED", "occurred_at": "2026-12-22T10:00:00.5Z",
         "payment_id": "p1", "payment_type": "ON_US", "from_account": "A", "to_account": "B", "amount_paise": 500}


# Only finished payments count for the risk score.
def test_only_posted_payments_are_scored():
    p = to_payment(EVENT, 3)
    assert (p.id, p.src, p.dst, p.amount, p.ts % 60) == (3, "A", "B", 500, 0.5)
    assert to_payment(EVENT | {"to_state": "PENDING"}, 0) is None
    assert to_payment(EVENT | {"event_type": "ledger.entry.posted"}, 0) is None


# The live program must compute the same numbers as the training did. If not, the model gets nonsense.
def test_live_scoring_uses_exactly_the_training_features():
    """Same payments, late and out of order: the numbers given to the model must equal the training code's numbers."""
    given = []
    # A fake model that only writes down what it was given.
    model = SimpleNamespace(num_feature=lambda: 21, predict=lambda X: given.extend(X.tolist()) or np.zeros(len(X)))
    s = Scorer(model, level=1.0)
    s.accounts = {a: Account(a, "CUSTOMER", START - DAY) for a in "AB"}
    payments = [to_payment(EVENT | {"payment_id": str(i), "occurred_at": f"2026-12-22T10:0{m}:00Z"}, i) for i, m in enumerate((4, 1, 3))]
    # Score two first, then a third one that happened between them.
    s.score(payments[:2])
    assert s.score(payments[2:]) == []  # 10:03 arrives after 10:04 was already scored.
    # Now build the same history by hand, in the right time order.
    in_order = History(START - DAY)
    for p in sorted(payments[:3], key=lambda p: p.ts)[:2]:
        in_order.add(p, "A")
    # Both ways must give the same numbers.
    assert given[-2] == pytest.approx([np.float32(v) for v in features(in_order, s.accounts["A"], payments[2].ts).values()])


# The made-up past of the bank must end just now, and the clean people must really be clean.
def test_the_warm_up_ends_now_and_starts_with_innocent_people():
    world, now = simulate(3, customers=300, merchants=20), time.time()
    past, people, shops, mules = warm_up(world, now)
    latest = max(p[1] for p in past["payments"])
    assert now - 3 * 3600 < latest < now  # The history ends just before the live payments begin...
    assert abs(((now - latest) - (START + DEMO_DAY * DAY + (now - START) % DAY - max(p.ts for p in world.payments if p.ts < START + DEMO_DAY * DAY + (now - START) % DAY)))) < 1
    # Everybody who took part in an attack.
    guilty = {m for a in world.attacks for m in a.mules}
    assert people and shops and mules and not guilty & {*people, *mules}
    assert not set(people) & set(mules)


@pytest.fixture
# A fake bank: it only notes which buttons were pressed. So the test needs no real services.
def client():
    bank = SimpleNamespace(stopping=False, rate=3.0, pay_once=lambda **kw: pressed.append(("pay", kw)), traffic_on=threading.Event(), busy=threading.Lock(), say=lambda *a: None,
                           **{n: (lambda n=n, **kw: pressed.append((n, kw) if kw else n)) for n in ("attack", "kill_worker", "kill_ledger", "bad_network", "same_payment_100_times", "settle", "prove")})
    pressed: list[str] = []
    c = TestClient(app.create_app(bank, SimpleNamespace(latest=None)), base_url="http://localhost")
    c.pressed, c.bank = pressed, bank
    return c


# Protection against CSRF: another website may not press our buttons through your browser.
def test_another_website_cannot_press_the_buttons(client):
    assert client.post("/api/do/kill-ledger").status_code == 403  # No X-Hawk header: a plain cross-site form post.
    assert client.post("/api/do/kill-ledger", headers={"X-Hawk": "1", "Host": "evil.example"}).status_code == 400  # DNS rebinding.
    assert client.post("/api/clear/00000000-0000-0000-0000-000000000000").status_code == 403
    assert client.pressed == []


# One button at a time, and only buttons from the list.
def test_buttons_run_one_at_a_time_and_only_known_ones(client):
    ok = {"X-Hawk": "1"}
    # 202 = accepted, the work goes on in the background.
    assert client.post("/api/do/attack", headers=ok).status_code == 202
    time.sleep(0.2)
    assert client.pressed == ["attack"]
    # 404 = there is no such button.
    assert client.post("/api/do/__class__", headers=ok).status_code == 404
    # 409 = busy, try again later.
    with client.bank.busy:
        assert client.post("/api/do/prove", headers=ok).status_code == 409


# A simulation is a list of steps. They must run in the given order with the given settings.
def test_a_visitors_simulation_runs_its_steps_in_order_with_its_settings(client):
    plan = {"rate": 6, "steps": [{"do": "kill-worker", "seconds": 5}, {"do": "attack", "victims": 5, "rupees": 900}, {"do": "pay", "to": "bank"}]}
    assert client.post("/api/run", json=plan).status_code == 403  # Another website cannot start one.
    assert client.post("/api/run", json=plan, headers={"X-Hawk": "1"}).status_code == 202
    time.sleep(0.2)
    assert client.pressed == [("kill_worker", {"seconds": 5}), ("attack", {"victims": 5, "rupees": 900}), ("pay", {"to": "bank", "rupees": 500})]
    assert client.bank.rate == 6 and client.bank.traffic_on.is_set()


@pytest.mark.parametrize("plan", [{"rate": 500}, {"steps": [{"do": "attack", "victims": 10_000}]}, {"steps": [{"do": "prove"}]},
                                  {"steps": [{"do": "same-100", "copies": 1e6}]}, {"steps": [{"do": "pay", "rupees": -5}]},
                                  {"steps": [{"do": "bad-network", "mode": "rm -rf"}]}, {"steps": [{"do": "pay"}] * 7}])
# Too fast, too many steps, unknown steps: 422 = I understand the request, but the values are not allowed.
def test_a_simulation_beyond_the_limits_is_refused(client, plan):
    assert client.post("/api/run", json=plan, headers={"X-Hawk": "1"}).status_code == 422
    assert client.pressed == []


# The numbers page must be in the text format that Prometheus reads.
def test_metrics_speak_prometheus():
    text = frame.metrics({"states": [{"state": "POSTED", "n": 5}], "breaks": [], "p50_ms": 3.0, "p99_ms": None, "alerts": [],
                          "books": {"debits": 7, "credits": 7}, "cdc": {"bytes": 1}, "worker": {"behind": 0, "alive": True}})
    assert 'hawk_payments_total{state="POSTED"} 5\n' in text and "hawk_debits_minus_credits_paise 0\n" in text
