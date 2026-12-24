"""app.py - the UPI Switch Simulator's HTTP API (ARCHITECTURE.md sections 5.3, 5.5 and 7).

What this file does: pretends to be the national payment switch plus every other bank.
  POST /sim/upi/pay           Hawk sends a payment out (idempotent by RRN).
  GET  /sim/upi/status/{rrn}  "What happened to this RRN?" -> SUCCESS / FAILED / VOIDED / NOT_FOUND
  POST /sim/upi/void/{rrn}    "Block this RRN forever" -> VOIDED / ALREADY_SUCCESS / ALREADY_FAILED
  POST /sim/admin/faults      Turn on a failure for the next payments (tests and chaos only).
  POST /sim/admin/inward      Make someone at another bank pay a Hawk customer.
  POST /sim/admin/refund      Make the other bank refund one of Hawk's outward payments.
  GET  /sim/admin/truth       The true network log. Used by tests, reconciliation and, later, `hawk prove`.
  POST /sim/settlement/close  Phase 5: close a settlement cycle and write its file (optionally with faults).
  GET  /sim/settlement/files[/{cycle}]  Phase 5: list closed cycles / download one file.
  GET  /sim/admin/fault-manifest        Phase 5: the hidden answer key (measurement only).
Why it exists: a ledger has to cope with a network that is slow, loses messages, or
  answers late. This simulator can do all of that on purpose, and it remembers the
  TRUTH, so tests can check that Hawk's books match what really happened.
Who uses it: the Ledger Service (switchclient/SwitchClient.java), the Java tests, the
  Phase 3 kill test, and compose.yaml (service "switch").
What it uses: store.py (Postgres), httpx (to push inward payments to the ledger).
Run it: uv run uvicorn hawk.switch.app:create_app --factory --port 8090
  Settings come from environment variables: SWITCH_DB_DSN and LEDGER_URL.
Safe to change: fault types and delays. CAREFUL: never let /sim/upi/pay change an RRN
  that already exists; that is what makes retries and VOID safe.
Honest limit: there is no login on the admin endpoints. Keep the port on your laptop only.
"""

from __future__ import annotations  # Allows modern type hints everywhere.

import logging  # Writes what the switch does to the console.
import os  # Reads environment variables.
import random  # Picks faults in CHAOS mode.
import secrets  # Makes random RRNs for inward payments.
import threading  # Runs the inward delivery loop next to the web server.
import time  # sleep() for slow or lost messages.
from contextlib import asynccontextmanager  # Start/stop hook for the app ("lifespan").

import httpx  # HTTP client for delivering inward payments to the ledger.
from fastapi import FastAPI, HTTPException  # Web framework and its error type.
from fastapi.responses import PlainTextResponse  # Phase 5: settlement files are sent as plain text.
from pydantic import BaseModel, Field  # Request bodies with automatic validation.

from hawk.switch.store import Store  # The truth database.

log = logging.getLogger("hawk.switch")  # Logger name shown in each log line.

# ---------------------------------------------------------------------------
# Fault injection. One rule at a time, applied to the next N outward payments.
# ---------------------------------------------------------------------------
# What each mode does to POST /sim/upi/pay:
#   NONE                 normal: record SUCCESS, answer at once.
#   DECLINE              the other bank says no: record FAILED, answer at once.
#   ACCEPT_THEN_TIMEOUT  record SUCCESS, then stay silent past Hawk's timeout ("money moved, reply lost").
#   DROP                 the request is lost: record nothing, stay silent, then answer 504.
#   LATE                 the request is stuck in the network: stay silent, THEN record SUCCESS,
#                        unless Hawk VOIDed the RRN in the meantime (the VOID wins).
#   CHAOS                pick one of the modes above at random for each payment (kill test).
MODES = {"NONE", "DECLINE", "ACCEPT_THEN_TIMEOUT", "DROP", "LATE", "CHAOS"}
# CHANGE ME: how often each mode happens in CHAOS. More bad modes = more recovery work.
CHAOS_WEIGHTS = {"NONE": 60, "DECLINE": 10, "ACCEPT_THEN_TIMEOUT": 10, "DROP": 10, "LATE": 10}


class Faults:
    """The active fault rule. A lock keeps it correct when many requests arrive at once."""

    def __init__(self) -> None:
        self.lock = threading.Lock()  # Requests run on many threads; only one may change the rule at a time.
        self.mode = "NONE"  # Current mode (see MODES).
        self.remaining = 0  # How many more payments get it. -1 = every payment until changed.
        self.delay_ms = 2000  # CHANGE ME: how long "silent" modes stay silent. Must exceed Hawk's read timeout.
        self.status_down = False  # True = status and VOID calls answer 503 (switch partly down).
        self.rng = random.Random(42)  # Seeded random numbers, so a CHAOS run can be repeated exactly.

    def take(self) -> str:
        """The mode for ONE payment. Uses up one of the remaining count."""
        with self.lock:
            if self.mode == "NONE" or self.remaining == 0:  # No rule active.
                return "NONE"
            if self.remaining > 0:  # Counted rule: one less to go.
                # Count one use down, but never the special value -1 ("for ever").
                self.remaining -= 1
            if self.mode == "CHAOS":  # Random pick by weight.
                return self.rng.choices(list(CHAOS_WEIGHTS), weights=list(CHAOS_WEIGHTS.values()))[0]
            return self.mode


# ---------------------------------------------------------------------------
# Request bodies. Field(...) rules are checked by FastAPI; bad input gets a 422 automatically.
# The switch's own API uses snake_case names (Python style).
# ---------------------------------------------------------------------------
class PayIn(BaseModel):
    rrn: str = Field(min_length=1, max_length=40)  # Hawk's reference for this payment.
    payer_account: str = Field(min_length=1, max_length=64)  # The Hawk account that pays.
    payee_vpa: str = Field(min_length=1, max_length=100)  # VPA = UPI address at the other bank, e.g. priya@otherbank.
    amount_paise: int = Field(gt=0)  # H3: whole paise above zero.


# The body of "set the fault rule". FastAPI refuses a request that does not fit.
class FaultsIn(BaseModel):
    mode: str = "NONE"  # One of MODES.
    count: int = -1  # How many payments get it; -1 = all until changed.
    delay_ms: int = Field(default=2000, ge=0, le=60_000)  # Silence length for slow modes.
    status_down: bool = False  # Also make status/VOID answer 503.
    seed: int = 42  # CHAOS random seed.


# The body of "send us money from another bank".
class InwardIn(BaseModel):
    to_account: str = Field(min_length=1, max_length=64)  # The Hawk account that receives.
    amount_paise: int = Field(gt=0)  # Whole paise above zero.
    payer_vpa: str = Field(default="someone@otherbank", min_length=1, max_length=100)  # The outside payer.


# The body of "give this earlier payment back".
class RefundIn(BaseModel):
    original_rrn: str = Field(min_length=1, max_length=40)  # The outward payment being returned.


# The body of "close the settlement day", with the mistakes to plant.
class SettlementCloseIn(BaseModel):
    """Phase 5: how many of each fault to inject into this cycle (all 0 = a clean file)."""
    drop: int = Field(default=0, ge=0, le=100)  # Lines left out -> MISSING_IN_SETTLEMENT.
    delay: int = Field(default=0, ge=0, le=100)  # Lines held to next cycle -> TIMING.
    amount: int = Field(default=0, ge=0, le=100)  # Wrong amounts -> AMOUNT_MISMATCH.
    duplicate: int = Field(default=0, ge=0, le=100)  # Lines written twice -> DUPLICATE.
    unknown: int = Field(default=0, ge=0, le=100)  # Lines nobody sent -> UNKNOWN_SETTLEMENT.
    flip_to_failed: int = Field(default=0, ge=0, le=100)  # Switch log loses a success -> MISSING_IN_NETWORK.
    flip_to_success: int = Field(default=0, ge=0, le=100)  # Switch log invents a success -> STATUS_MISMATCH.
    phantom: int = Field(default=0, ge=0, le=100)  # Inward Hawk never got -> MISSING_IN_LEDGER.
    seed: int = 7  # Same seed = same payments picked.


# Builds the web app. Tests pass their own settings; normally the environment decides.
def create_app(dsn: str | None = None, ledger_url: str | None = None, deliver: bool = True) -> FastAPI:
    """
    Builds the app. A factory (instead of a global app) lets tests pass their own database
    and switch the delivery loop off.
    """
    dsn = dsn or os.environ["SWITCH_DB_DSN"]  # CAREFUL: required; holds the switch DB password.
    ledger_url = ledger_url or os.environ.get("LEDGER_URL", "http://host.docker.internal:8080")  # CHANGE ME: where Hawk listens.
    store = Store(dsn)  # Truth database.
    faults = Faults()  # Fault rule, starts as NONE.
    stop = threading.Event()  # Set on shutdown to end the delivery loop.

    # A thread that brings inward payments to the ledger again and again until it answers.
    def deliver_loop() -> None:
        """
        Pushes inward payments to Hawk until Hawk gives a final answer. If Hawk is down or
        crashes mid-request, the payment stays DELIVERING and is sent again later.
        CAREFUL: sending the same RRN again is safe only because Hawk refuses a second
        payment with the same RRN (H5) and returns its first answer instead.
        """
        with httpx.Client(base_url=ledger_url, timeout=5.0) as client:  # CHANGE ME: 5 s per delivery attempt.
            while not stop.is_set():  # Run until the app shuts down.
                # One broken delivery must not stop the others.
                try:
                    for row in store.undelivered():  # Oldest first.
                        body = {  # The LEDGER's API uses camelCase names (Java style).
                            "rrn": row["rrn"],
                            "toAccount": row["payee"],
                            "amountPaise": row["amount_paise"],
                            "payerVpa": row["payer"],
                            "originalRrn": row["original_rrn"],
                        }
                        # The ledger may be down or slow. Then we simply try again in the next round.
                        try:
                            r = client.post("/internal/switch/inward", json=body)  # Hand it to Hawk.
                        except httpx.HTTPError as e:  # Hawk down or too slow: try again next round.
                            log.info("inward %s not delivered yet: %s", row["rrn"], e)
                            continue
                        if r.status_code != 200:  # Hawk crashed or said "try later" (503): keep it.
                            log.info("inward %s got HTTP %s, will retry", row["rrn"], r.status_code)
                            continue
                        answer = r.json()  # {"result": "ACCEPTED" | "REJECTED", "reason": ...}
                        status = "SUCCESS" if answer["result"] == "ACCEPTED" else "FAILED"  # Hawk's answer becomes the truth.
                        # The ledger answered: remember how it ended.
                        store.finish_inward(row["rrn"], status, answer.get("reason"))
                except Exception:  # Never let one bad round kill the loop (e.g. database restarting).
                    log.exception("delivery round failed")
                stop.wait(0.3)  # CHANGE ME: pause between rounds. Smaller = faster delivery, more load.

    @asynccontextmanager
    # Runs once when the app starts and once when it stops.
    async def lifespan(_: FastAPI):
        """Runs once at start-up and once at shutdown."""
        store.create_schema()  # Make sure the table exists.
        worker = threading.Thread(target=deliver_loop, name="inward-delivery", daemon=True)  # daemon = never blocks exit.
        if deliver:  # Tests of the switch alone switch this off.
            # Start the delivery thread together with the app.
            worker.start()
        yield  # The app serves requests while we are paused here.
        stop.set()  # Shutdown: ask the loop to finish.

    app = FastAPI(title="Hawk X3 UPI Switch Simulator", lifespan=lifespan)

    @app.get("/healthz")
    # "Are you alive?" Docker asks this every few seconds.
    def healthz() -> dict:
        """Liveness check used by Docker and Testcontainers."""
        return {"ok": True}

    # Plain "def" endpoints run on a thread pool, so a sleeping request never blocks the others.
    @app.post("/sim/upi/pay")
    # Hawk asks: please move this money to the other bank.
    def pay(body: PayIn) -> dict:
        """Hawk sends one payment out. Repeating the same RRN never pays twice."""
        existing = store.get(body.rrn)  # Retry of an RRN we already know?
        # This RRN was here before: give the same answer again. The network is idempotent too.
        if existing is not None:
            return answer(existing)  # Same answer as before (or VOIDED). Nothing new happens.
        mode = faults.take()  # Which failure (if any) this payment gets.
        if mode == "DROP":  # Lost on the way: nothing recorded.
            time.sleep(faults.delay_ms / 1000)  # Silence until Hawk gives up waiting.
            raise HTTPException(status_code=504, detail="request lost (simulated)")
        if mode == "LATE":  # Stuck in the network, arrives after Hawk stopped waiting.
            # Wait first, then accept. Hawk has stopped listening by then: this is how a late success is made.
            time.sleep(faults.delay_ms / 1000)
            row = store.record_outward(body.rrn, body.payer_account, body.payee_vpa, body.amount_paise, "SUCCESS", None)
            return answer(row)  # If Hawk VOIDed meanwhile, this says VOIDED and no money moved.
        if mode == "DECLINE":  # The other bank refuses.
            # Refused by the other bank.
            row = store.record_outward(body.rrn, body.payer_account, body.payee_vpa, body.amount_paise,
                                       "FAILED", "BENEFICIARY_BANK_DECLINED")
            return answer(row)
        # Accepted.
        row = store.record_outward(body.rrn, body.payer_account, body.payee_vpa, body.amount_paise, "SUCCESS", None)
        if mode == "ACCEPT_THEN_TIMEOUT":  # Money moved, but the reply is lost.
            # ...but in the "accept then timeout" mode the answer arrives too late.
            time.sleep(faults.delay_ms / 1000)
        return answer(row)

    @app.get("/sim/upi/status/{rrn}")
    # Hawk asks: what happened to this RRN?
    def status(rrn: str) -> dict:
        """Status inquiry: what does the network know about this RRN?"""
        if faults.status_down:  # Simulated outage: Hawk must keep the payment PENDING and try later.
            raise HTTPException(status_code=503, detail="status service down (simulated)")
        row = store.get(rrn)
        if row is None:  # Never seen. It may still be travelling (see LATE), so this is NOT a failure.
            return {"rrn": rrn, "status": "NOT_FOUND", "reason": None}
        return answer(row)

    @app.post("/sim/upi/void/{rrn}")
    # Hawk says: if you have not moved this money yet, never do it.
    def void(rrn: str) -> dict:
        """Blocks an RRN forever so a late copy can never land after Hawk refunded the customer."""
        if faults.status_down:
            raise HTTPException(status_code=503, detail="void service down (simulated)")
        row = store.void(rrn)  # Atomic: either our VOID or the earlier payment owns the RRN.
        # Already cancelled: same answer again.
        if row["status"] == "VOIDED":
            return {"rrn": rrn, "result": "VOIDED"}  # Blocked. Hawk may now reverse safely.
        # Too late, the money has moved. Hawk must accept that.
        if row["status"] == "SUCCESS":
            return {"rrn": rrn, "result": "ALREADY_SUCCESS"}  # Too late: the money moved. Hawk must post it.
        return {"rrn": rrn, "result": "ALREADY_FAILED"}  # It failed earlier. Hawk may reverse.

    @app.post("/sim/admin/faults")
    # Set the fault rule for the next payments.
    def set_faults(body: FaultsIn) -> dict:
        """Turns a fault rule on (or off with mode NONE)."""
        if body.mode not in MODES:
            raise HTTPException(status_code=422, detail=f"mode must be one of {sorted(MODES)}")
        with faults.lock:  # Change all fields together.
            # All values change together, under the lock.
            faults.mode = body.mode
            faults.remaining = body.count
            faults.delay_ms = body.delay_ms
            faults.status_down = body.status_down
            faults.rng = random.Random(body.seed)
        return {"mode": body.mode, "count": body.count, "delay_ms": body.delay_ms, "status_down": body.status_down}

    @app.post("/sim/admin/inward")
    # A customer of another bank pays one of ours.
    def inward(body: InwardIn) -> dict:
        """Someone at another bank pays a Hawk customer. Delivered to Hawk by the loop above."""
        rrn = "SW" + secrets.token_hex(7).upper()  # The network makes the RRN for inward payments (16 characters).
        store.add_inward(rrn, body.payer_vpa, body.to_account, body.amount_paise, None)
        return {"rrn": rrn, "status": "DELIVERING"}

    @app.post("/sim/admin/refund")
    # The other bank gives back an earlier payment.
    def refund(body: RefundIn) -> dict:
        """The other bank returns a successful outward payment as a NEW inward payment."""
        original = store.get(body.original_rrn)
        # Only a successful outward payment can be given back.
        if original is None or original["direction"] != "OUTWARD" or original["status"] != "SUCCESS":
            raise HTTPException(status_code=409, detail="only a successful outward payment can be refunded")
        rrn = "SW" + secrets.token_hex(7).upper()  # The refund gets its OWN RRN, linked to the original.
        try:
            # A refund is an ordinary inward payment that names the original RRN.
            store.add_inward(rrn, original["payee"], original["payer"], original["amount_paise"], body.original_rrn)
        except Exception as e:  # The UNIQUE original_rrn refused a second refund.
            raise HTTPException(status_code=409, detail="this payment was already refunded") from e
        return {"rrn": rrn, "status": "DELIVERING", "original_rrn": body.original_rrn}

    @app.get("/sim/admin/truth")
    # What really happened, for the judge. A real bank could never ask this; a simulator can.
    def truth() -> list[dict]:
        """Everything the network knows. The ledger never calls this."""
        return store.truth()

    # ---- Phase 5: settlement ----------------------------------------------------------

    @app.post("/sim/settlement/close")
    # Make today's settlement file.
    def close_settlement(body: SettlementCloseIn) -> dict:
        """Closes the next cycle and creates its file. Faults (if any) go to the hidden manifest."""
        faults = body.model_dump(exclude={"seed"})  # e.g. {"drop": 2, "delay": 0, ...}
        return store.close_cycle(faults, body.seed)  # Public facts only: cycle, file name, SHA-256.

    @app.get("/sim/settlement/files")
    # Which files are there?
    def settlement_files() -> list[dict]:
        """Which cycles are closed (no file contents)."""
        return store.settlement_files()

    @app.get("/sim/settlement/files/{cycle}", response_class=PlainTextResponse)
    # One file as text.
    def settlement_file(cycle: int) -> str:
        """Downloads one cycle's file, byte for byte the same every time."""
        row = store.settlement_file(cycle)
        if row is None:
            raise HTTPException(status_code=404, detail=f"cycle {cycle} is not closed")
        return row["file_text"]

    @app.get("/sim/admin/fault-manifest")
    # The answer key: which mistakes were planted where. Only tests may read it.
    def fault_manifest() -> list[dict]:
        """The answer key for measuring reconciliation. CAREFUL: reconciliation must never call this."""
        return store.fault_manifest()

    return app


# The same short answer format for all calls.
def answer(row: dict) -> dict:
    """The switch's reply for one row of truth."""
    return {"rrn": row["rrn"], "status": row["status"], "reason": row["reason"]}
