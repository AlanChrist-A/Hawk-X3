"""app.py - the Control API: feeds the Control Room and carries out its buttons (Phase 12).

  GET  /api/stream          Server-Sent Events: one frame (frame.py) per second
  POST /api/do/{button}     attack, kill-worker, kill-ledger, bad-network, same-100, settle, prove, traffic
  POST /api/run             a visitor's own simulation: up to 6 steps with their settings, one after another
  GET  /api/payment/{id}    one payment's real history: states and ledger entries
  POST /api/clear/{account} a person clears an alert and unblocks the account
  GET  /metrics             for Prometheus
  GET  /                    the built React page (web/dist)
CAREFUL: there is no login, and the buttons kill things. Three guards keep it on this laptop:
  it listens on 127.0.0.1 only; TrustedHost refuses requests addressed to any other name (DNS rebinding);
  every POST needs the header X-Hawk, which another website cannot send without a permission we never give.
"""

from __future__ import annotations

# Standard library: JSON text, environment settings, threads, time, unique ids, file paths.
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Annotated, Literal

# psycopg talks to Postgres. FastAPI turns Python functions into web addresses.
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
# Pydantic checks incoming data against the classes below, before our code sees it.
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from hawk.live import frame
from hawk.live.bank import ROOT, Bank
from hawk.prove.sources import AUDIT_DSN

# Where `npm run build` puts the finished page.
PAGE = ROOT / "web" / "dist"


# One class per kind of step. CAREFUL: these limits are the only thing between a visitor's slider and the real bank.
class Attack(BaseModel):
    # Literal = exactly this word and nothing else.
    do: Literal["attack"]
    # Field(standard value, ge = at least, le = at most).
    victims: int = Field(11, ge=3, le=20)
    rupees: float = Field(6_000, ge=500, le=20_000)


class KillLedger(BaseModel):
    do: Literal["kill-ledger"]
    seconds: float = Field(4, ge=1, le=20)


class KillWorker(BaseModel):
    do: Literal["kill-worker"]
    seconds: float = Field(15, ge=2, le=40)


class BadNetwork(BaseModel):
    do: Literal["bad-network"]
    payments: int = Field(15, ge=1, le=50)
    mode: Literal["CHAOS", "DROP", "LATE", "DECLINE", "ACCEPT_THEN_TIMEOUT"] = "CHAOS"


class Same(BaseModel):
    do: Literal["same-100"]
    copies: int = Field(100, ge=2, le=200)
    rupees: float = Field(42, ge=1, le=5_000)


class Settle(BaseModel):
    do: Literal["settle"]
    drop: int = Field(1, ge=0, le=3)
    amount: int = Field(1, ge=0, le=3)
    duplicate: int = Field(1, ge=0, le=3)
    unknown: int = Field(1, ge=0, le=3)


class Pay(BaseModel):
    do: Literal["pay"]
    to: Literal["customer", "shop", "bank"] = "customer"
    rupees: float = Field(500, ge=1, le=100_000)


# One Step can be any of the seven classes. The field "do" tells Pydantic which one.
Step = Annotated[Attack | KillLedger | KillWorker | BadNetwork | Same | Settle | Pay, Field(discriminator="do")]


class Plan(BaseModel):
    rate: float = Field(3, ge=0.5, le=8)  # Honest payments per second.
    # At most 6 steps in one plan.
    steps: list[Step] = Field(default=[], max_length=6)


# hawk_audit may only read, so this can never change the books.
TRACE = {
    # The history of one payment. %s is filled in safely by psycopg, never by gluing text together.
    "states": "SELECT to_state AS state, reason, extract(epoch FROM at)::float8 AS at FROM payment_transitions WHERE payment_id = %s ORDER BY payment_transitions.at",
    "entries": """SELECT a.name, a.kind, e.side, e.amount_paise AS paise, e.balance_after AS balance, extract(epoch FROM e.posted_at)::float8 AS at
                  FROM journals j JOIN ledger_entries e ON e.journal_id = j.id JOIN accounts a ON a.id = e.account_id
                  WHERE j.payment_id = %s ORDER BY e.posted_at, j.id, e.side DESC""",
}


class Camera:
    """Takes one frame per second on its own thread; every browser gets the same one."""

    def __init__(self, bank: Bank, record_to: Path | None = None) -> None:
        # latest = the newest frame, or None before the first one.
        self.bank, self.record_to, self.latest = bank, record_to, None
        # daemon=True: this thread ends together with the program.
        threading.Thread(target=self.run, daemon=True).start()

    def run(self) -> None:
        db = None
        # During the drill every frame is also written to a file, one JSON line each.
        out = open(self.record_to, "w", encoding="utf-8") if self.record_to else None
        while not self.bank.stopping:
            try:
                # Connect once and keep the connection. `db or ...` connects only when there is none.
                db = db or psycopg.connect(AUDIT_DSN, autocommit=True, connect_timeout=3)
                self.latest = frame.take(db, self.bank)
                # flush = write to disk now, so nothing is lost if we are stopped.
                if out:
                    out.write(json.dumps(self.latest) + "\n")
                    out.flush()
            except psycopg.Error as ex:
                print(f"no frame: {ex}", flush=True)
                db = None  # Reconnect next time.
            # CHANGE ME: seconds between two frames.
            time.sleep(1)


# Runs before every POST. No header, no action (403 = not allowed).
def only_our_page(x_hawk: str | None = Header(default=None)) -> None:
    if x_hawk is None:
        raise HTTPException(403, "missing X-Hawk header")


def create_app(bank: Bank, camera: Camera) -> FastAPI:
    app = FastAPI(title="Hawk X3 Control API")
    # Docker's Prometheus reaches us as host.docker.internal; browsers cannot be tricked into using that name for us.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "host.docker.internal"])
    # Button name -> the function that does it.
    slow = {"attack": bank.attack, "kill-worker": bank.kill_worker, "kill-ledger": bank.kill_ledger, "bad-network": bank.bad_network,
            "same-100": bank.same_payment_100_times, "settle": bank.settle, "prove": bank.prove}
    running = threading.Lock()  # One visitor simulation at a time.

    @app.get("/api/stream")
    def stream() -> StreamingResponse:
        # A generator: it hands over one frame after another, without ever ending by itself.
        def frames():
            last = None
            while not bank.stopping:
                # Send only when there is a new frame.
                if camera.latest is not last:
                    last = camera.latest
                    # This exact text format ("data: ...", then an empty line) is what Server-Sent Events require.
                    yield f"data: {json.dumps(last)}\n\n"
                time.sleep(0.2)
        return StreamingResponse(frames(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    # 202 = "accepted, I am working on it". The answer comes at once; the action goes on in a thread.
    @app.post("/api/do/{button}", status_code=202, dependencies=[Depends(only_our_page)])
    def do(button: str) -> dict:
        # The traffic button switches between on and off.
        if button == "traffic":
            bank.traffic_on.clear() if bank.traffic_on.is_set() else bank.traffic_on.set()
            return {"traffic": bank.traffic_on.is_set()}
        if button not in slow:
            raise HTTPException(404, "no such button")
        # 409 = conflict: somebody is already using the bank.
        if bank.busy.locked():
            raise HTTPException(409, "another action is still running")

        def press() -> None:
            try:
                slow[button]()
            except Exception as ex:  # noqa: BLE001 - shown on the timeline instead of dying silently on a thread.
                bank.say(f"{button} failed: {ex!r}", "bad")
        # Run in the background, so the browser does not wait.
        threading.Thread(target=press, daemon=True).start()
        return {"started": button}

    @app.post("/api/run", status_code=202, dependencies=[Depends(only_our_page)])
    # FastAPI has already checked `plan` against the limits above.
    def run(plan: Plan) -> dict:
        # acquire(blocking=False) = take the lock if it is free, never wait for it.
        if bank.busy.locked() or not running.acquire(blocking=False):
            raise HTTPException(409, "another simulation is still running")
        bank.rate = plan.rate
        bank.traffic_on.set()

        def fly() -> None:
            try:
                # One step after the other.
                for step in plan.steps:
                    # The settings as a dict; pop takes out "do" and uses it to choose the function.
                    settings = step.model_dump()
                    (slow | {"pay": bank.pay_once})[settings.pop("do")](**settings)
                bank.say("Your simulation has finished", "good")
            except Exception as ex:  # noqa: BLE001 - shown on the timeline, like the single buttons.
                bank.say(f"your simulation stopped: {ex!r}", "bad")
            # finally runs in every case, so the lock can never stay closed.
            finally:
                running.release()
        threading.Thread(target=fly, daemon=True).start()
        return {"started": len(plan.steps)}

    @app.get("/api/payment/{payment}")
    # uuid.UUID: anything that is not a real id is refused with 422 before it reaches the database.
    def payment(payment: uuid.UUID) -> dict:
        with psycopg.connect(AUDIT_DSN, connect_timeout=3, row_factory=psycopg.rows.dict_row) as db:
            return {name: db.execute(sql, (payment,)).fetchall() for name, sql in TRACE.items()}

    @app.post("/api/clear/{account}", dependencies=[Depends(only_our_page)])
    def clear(account: uuid.UUID) -> dict:
        # A person says: this customer is honest.
        bank.clear(str(account))
        return {"cleared": str(account)}

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics() -> str:
        # No frame yet: empty text.
        return frame.metrics(camera.latest) if camera.latest else ""

    # Only when the page was built. html=True serves index.html for "/".
    if PAGE.exists():
        app.mount("/", StaticFiles(directory=PAGE, html=True))
    return app


def serve(bank: Bank, camera: Camera) -> None:
    import uvicorn

    # HAWK_CONTROL_BIND exists for the same reason as HAWK_LEDGER_BIND. CAREFUL: anything but 127.0.0.1 exposes the kill buttons.
    # Start the web server. It runs until Ctrl+C.
    uvicorn.run(create_app(bank, camera), host=os.environ.get("HAWK_CONTROL_BIND", "127.0.0.1"), port=8070, log_level="warning")
