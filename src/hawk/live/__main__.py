"""hawk live - the running bank with its Control Room (Phase 12).

  hawk live              start the bank and open http://127.0.0.1:8070 (Ctrl+C stops it)
  hawk live --fresh      the same, but first wipe Hawk's local test data
  hawk live --drill      the scripted live run: wipes, presses every button, checks the result, records it
Needs: Docker Desktop, the risk libraries (uv sync --group risk) and a trained model (hawk risk compare).
"""

from __future__ import annotations

# argparse reads the options typed after the command.
import argparse
import json
import threading
import time

import psycopg

from hawk.live.app import Camera, serve
from hawk.live.bank import OUT, Bank
from hawk.phase3.kill_test import kill_tree
from hawk.prove.sources import AUDIT_DSN


# argv = the words after `hawk live`. Returns 0 when all is well (the usual rule for programs).
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hawk live", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    # store_true: the option is False unless somebody types it.
    ap.add_argument("--fresh", action="store_true", help="CAREFUL: wipes Hawk's local test data first")
    ap.add_argument("--drill", action="store_true", help="CAREFUL: wipes too; runs the script and exits")
    ap.add_argument("--no-lake", action="store_true", help="drill only: judge without the Spark lake")
    args = ap.parse_args(argv)
    bank = Bank()
    # Whatever happens in here, `finally` below stops the programs we started.
    try:
        bank.open(fresh=args.fresh or args.drill)
        # The camera records only during the drill.
        camera = Camera(bank, OUT / "recording.jsonl" if args.drill else None)
        bank.start_worker()
        # Normal mode: run until Ctrl+C.
        if not args.drill:
            bank.traffic_on.set()
            threading.Thread(target=bank.review, daemon=True).start()
            print("Control Room: http://127.0.0.1:8070")
            serve(bank, camera)
            return 0
        threading.Thread(target=serve, args=(bank, camera), daemon=True).start()  # So you can watch the drill live.
        # Drill mode: press all buttons by script and judge the result.
        report = drill(bank, with_lake=not args.no_lake)
        (OUT / "drill.json").write_text(json.dumps(report, indent=2, default=str))
        print(json.dumps(report, indent=2, default=str))
        print("RESULT:", "PASSED" if report["passed"] else "FAILED")
        return 0 if report["passed"] else 1
    # Runs in every case, also after an error or Ctrl+C.
    finally:
        bank.close()


def ask(sql: str, *params) -> list[tuple]:
    # One question to the database, with the read-only login.
    with psycopg.connect(AUDIT_DSN) as db:
        return db.execute(sql, params).fetchall()


def wait_until(what: str, ready, seconds: float) -> float:
    """Seconds it took. Raises if it never happened."""
    # ready = a function that says True when we can go on.
    started = time.time()
    while time.time() - started < seconds:
        if ready():
            return round(time.time() - started, 1)
        # Ask twice a second.
        time.sleep(0.5)
    raise RuntimeError(f"never happened within {seconds:.0f} s: {what}")


def drill(bank: Bank, with_lake: bool) -> dict:
    """Phase 12's test: the worker is dead during the attack. Payments must continue, scoring must catch up,
    the mules must end up blocked, and at the end every paisa must still agree."""
    # The worker is alive (it wrote its time in the last 6 seconds) and has nothing left to read.
    alive = lambda: ask("SELECT coalesce(beat_at > now() - interval '6 seconds', false) AND behind = 0 FROM risk.worker")[0][0]  # noqa: E731
    # How many payments are finished.
    posted = lambda: ask("SELECT count(*) FROM payments WHERE state = 'POSTED'")[0][0]  # noqa: E731
    bank.traffic_on.set()  # First: the Kafka topic the worker waits for appears with the first payment.
    wait_until("the risk worker is up and has caught up", alive, 120)
    time.sleep(20)  # Calm, honest traffic.
    # Take the numbers of the calm time, to compare later.
    scored_calm = ask("SELECT scored FROM risk.worker")[0][0]
    calm_alerts = ask("SELECT count(*) FROM risk.alerts")[0][0]
    # Two disturbances first: 100 copies of one payment, and a bad network.
    bank.same_payment_100_times()
    bank.bad_network()

    # The worker dies, THEN the attack starts.
    kill_tree(bank.worker)
    bank.say("Risk worker KILLED. Payments must continue", "bad")
    # Count before and after the attack: the difference shows that payments went on.
    before = posted()
    attack = bank.attack()
    during = posted() - before
    # New alerts during the attack. It must be 0, because nobody was watching.
    unseen = ask("SELECT count(*) FROM risk.alerts")[0][0] - calm_alerts
    # Now the worker comes back and reads everything it missed.
    bank.start_worker()
    # How many of OUR mules are blocked.
    mules = "SELECT count(*) FROM risk.alerts WHERE account_id = ANY(%s::uuid[]) AND blocked_at IS NOT NULL"
    caught_after = wait_until("a mule is caught and blocked", lambda: ask(mules, bank.mules)[0][0] > 0, 120)
    wait_until("scoring caught up", alive, 60)
    time.sleep(5)
    bank.say("The worker caught up and the ring is blocked", "good")
    second = bank.attack()  # The same ring tries again; now the worker is awake.
    # One more disturbance: the ledger dies too.
    bank.kill_ledger()
    time.sleep(8)
    # Then the settlement day and the final check.
    bank.settle()
    proof = bank.prove(with_lake)
    # Who was reported, and why.
    alerted = {str(a): r for a, r in ask("SELECT account_id, reasons FROM risk.alerts")}
    blocked = ask(mules, bank.mules)[0][0]
    # The six things that must be true. One False means the drill failed.
    checks = {
        "payments continued while the worker was dead": during > 0 and bank.sent["unanswered"] == 0,
        "nobody was watching during the attack": unseen == 0,
        "honest traffic was scored before the attack": scored_calm > 0,
        "a mule was caught after the restart": blocked > 0,
        "the second attack was stopped": any(h["state"] == "FAILED" for h in second["hops"]),
        "hawk prove passed": proof["passed"],
    }
    # The report. It also lists honest customers that were stopped by mistake: hiding them would be dishonest.
    return {"passed": all(checks.values()), "checks": checks, "payments_posted_during_outage": during,
            "seconds_from_restart_to_block": caught_after, "mules_blocked": f"{blocked} of {len(bank.mules)}",
            "honest_customers_alerted": sorted(bank.names.get(a, a) for a in alerted if a not in bank.mules),
            "reasons": {bank.names.get(a, a): r for a, r in alerted.items()},
            "first_attack": attack, "second_attack": second, "answers": dict(bank.sent),
            "proof": f"{sum(c['status'] == 'PASS' for c in proof['checks'])} of {len(proof['checks'])}"}
