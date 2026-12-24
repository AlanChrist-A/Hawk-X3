"""crash_test.py - Phase 0 proof that a killed consumer loses no rows.

What this file does, step by step:
    1. Registers the Debezium connector and waits until it is RUNNING.
    2. Inserts --rows test rows into Postgres (the source of truth).
    3. Starts crash_consumer.py, waits until about half the rows are saved, then
       hard-kills it (like pulling the power cable: no cleanup code runs).
    4. Starts the consumer again and lets it finish.
    5. Compares the row count and money total in Postgres with what the consumer saved.
       Exits with code 1 if even one row or one paisa is missing.
Why it exists:
    It is the "Done when" check for Phase 0 in docs/IMPLEMENTATION_PLAN.md.
Who uses it:
    You: uv run python -m hawk.phase0.crash_test   (with the core profile running)
What it uses:
    psycopg (Postgres), urllib (Kafka Connect REST API), crash_consumer.py.
Safe to change:
    The CHANGE ME values. Results are saved in data/phase0/.
"""

import argparse  # Reads command-line options.
import json  # Reads the connector file and writes the result report.
import random  # Makes random payment amounts.
import sqlite3  # Reads the consumer's sink file.
import subprocess  # Starts and kills the consumer as a separate process.
import sys  # Gives the path of the current Python, and exit codes.
import time  # Waiting and timestamps.
import urllib.request  # Talks to Kafka Connect's REST API without extra libraries.
from datetime import datetime  # Builds a readable run ID.
from pathlib import Path  # Safe file paths on Windows and Linux.

import psycopg  # Postgres driver.

ROOT = Path(__file__).resolve().parents[3]  # Project folder: src/hawk/phase0 -> three levels up.
CONNECTOR_FILE = ROOT / "connect" / "phase0-connector.json"  # Debezium settings.
CONNECT_URL = "http://127.0.0.1:8083/connectors/phase0-events"  # Kafka Connect REST address for our connector.
# CAREFUL: local-only practice password, the same one set in compose.yaml.
PG_DSN = "host=127.0.0.1 port=5442 dbname=hawk user=hawk password=hawk_local_only"


# One HTTP call, using only the standard library.
def http(method: str, url: str, body: dict | None = None) -> dict:
    """Send one HTTP request and return the JSON reply as a dict."""
    data = json.dumps(body).encode() if body is not None else None  # Body as JSON bytes, or nothing.
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:  # Send it; fail after 10 seconds.
        return json.loads(resp.read() or b"{}")  # Parse the reply (empty reply = empty dict).


# Gives Debezium its settings and waits until it runs.
def register_connector(timeout_s: float = 120) -> None:
    """Create or update the Debezium connector, then wait until it and its task are RUNNING."""
    config = json.loads(CONNECTOR_FILE.read_text())  # Load connect/phase0-connector.json.
    deadline = time.monotonic() + timeout_s  # Stop trying after this moment.
    while True:  # Kafka Connect can take a while to boot, so keep retrying.
        # Not ready yet? Try again until the time is up.
        try:
            http("PUT", f"{CONNECT_URL}/config", config)  # PUT = create it, or update it if it exists.
            status = http("GET", f"{CONNECT_URL}/status")  # Ask how it is doing.
            tasks = status.get("tasks", [])  # The worker that actually streams changes.
            if status["connector"]["state"] == "RUNNING" and tasks and tasks[0]["state"] == "RUNNING":
                print("Debezium connector: RUNNING")  # Ready.
                return  # Done.
        except Exception as exc:  # Connect not up yet, or connector still starting.
            last_error = exc  # Keep it to show if we time out.
        else:
            last_error = None  # The call worked, the connector just is not RUNNING yet.
        if time.monotonic() > deadline:  # Waited too long.
            raise RuntimeError(f"Connector not RUNNING after {timeout_s}s: {last_error}")
        time.sleep(3)  # Wait a little, then try again.


# Puts many rows into Postgres.
def insert_rows(run_id: str, rows: int, seed: int) -> tuple[int, int]:
    """Insert test rows, then return (count, total paise) as Postgres sees them."""
    rng = random.Random(seed)  # Seeded random = the same amounts every time with the same seed.
    amounts = [rng.randint(100, 500_000) for _ in range(rows)]  # Rs 1.00 to Rs 5,000.00, in paise.
    with psycopg.connect(PG_DSN) as conn:  # Open a connection; closes automatically.
        with conn.cursor() as cur:  # A cursor sends SQL.
            # COPY = Postgres's fast bulk-load path. Much faster than 10,000 single INSERTs.
            with cur.copy("COPY phase0_events (run_id, amount_paise) FROM STDIN") as copy:
                for amount in amounts:  # Send one row at a time down the COPY stream.
                    copy.write_row((run_id, amount))
        conn.commit()  # One transaction: all rows become visible together.
        with conn.cursor() as cur:  # Read back what Postgres actually stored.
            # Count them, so we know what must arrive.
            cur.execute("SELECT count(*), coalesce(sum(amount_paise), 0) FROM phase0_events WHERE run_id = %s", (run_id,))
            count, total = cur.fetchone()  # Postgres is the source of truth for the comparison.
    return int(count), int(total)  # Plain ints for the report.


# What has arrived so far: rows, money, and the number of runs.
def sink_numbers(sink: Path) -> tuple[int, int, int]:
    """Return (unique rows, total paise, deliveries including duplicates) from the sink."""
    if not sink.exists():  # Consumer has not created the file yet.
        return 0, 0, 0
    for _ in range(20):  # Retry briefly: right after a kill, SQLite may be busy repairing its WAL file.
        db = sqlite3.connect(sink, timeout=5)  # Open read access; wait up to 5 s if the file is locked.
        # The table may not exist yet.
        try:
            count, total = db.execute("SELECT count(*), coalesce(sum(amount_paise), 0) FROM received").fetchone()
            row = db.execute("SELECT v FROM stats WHERE k = 'deliveries'").fetchone()  # May be missing very early.
            return int(count), int(total), int(row[0]) if row else 0
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):  # Consumer has not created its tables yet.
                return 0, 0, 0
            time.sleep(0.25)  # Locked or busy: wait and try again instead of reporting a fake 0.
        finally:
            db.close()  # Always close the file.
    raise RuntimeError(f"Could not read sink file {sink}")  # Never silently report wrong numbers.


# The command that starts the consumer.
def consumer_cmd(run_id: str, sink: Path, pause: float) -> list[str]:
    """Build the command that starts crash_consumer.py with the same Python we are using."""
    return [sys.executable, "-m", "hawk.phase0.crash_consumer", "--run-id", run_id, "--sink", str(sink),
            "--pause-after-batch", str(pause)]


# The test: write rows, kill the consumer in the middle, start it again, compare.
def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 0 CDC crash test")
    parser.add_argument("--rows", type=int, default=10_000)  # CHANGE ME: rows to insert. The plan says 10,000.
    parser.add_argument("--kill-at", type=float, default=0.5)  # CHANGE ME: kill when this share of rows is saved (0.5 = half).
    parser.add_argument("--seed", type=int, default=42)  # CHANGE ME: random seed for amounts.
    # Slows the first consumer so the kill lands mid-stream instead of after it already finished.
    parser.add_argument("--pause", type=float, default=0.3)
    args = parser.parse_args()

    run_id = datetime.now().strftime("run-%Y%m%d-%H%M%S")  # Unique name for this run.
    out_dir = ROOT / "data" / "phase0"  # Where results go.
    out_dir.mkdir(parents=True, exist_ok=True)  # Create the folder if needed.
    sink = out_dir / f"sink-{run_id}.sqlite"  # This run's sink file.
    # Print what we sent.
    print(f"Run ID: {run_id}")

    register_connector()  # Step 1: make sure Debezium is streaming.
    pg_count, pg_total = insert_rows(run_id, args.rows, args.seed)  # Step 2: write the source rows.
    print(f"Postgres: {pg_count} rows, {pg_total} paise")

    # Step 3: start the consumer, then kill it about halfway.
    first = subprocess.Popen(consumer_cmd(run_id, sink, args.pause))  # Runs in parallel with this script.
    kill_target = int(pg_count * args.kill_at)  # Number of saved rows at which we kill it.
    while sink_numbers(sink)[0] < kill_target:  # Not halfway yet.
        if first.poll() is not None:  # The consumer already exited on its own.
            print("FAIL: consumer finished before it could be killed. Raise --pause or --rows.")
            return 1
        time.sleep(0.05)  # Check again in 50 ms.
    first.kill()  # CAREFUL: hard kill (TerminateProcess on Windows, SIGKILL on Linux). No cleanup runs.
    first.wait()  # Wait until the operating system confirms it is gone.
    at_kill = sink_numbers(sink)  # How far it got before dying.
    # The kill came in the middle of the work, as planned.
    print(f"Killed consumer with {at_kill[0]} of {pg_count} rows saved")

    # Step 4: restart at full speed. It resumes from the last offset committed to Kafka.
    second = subprocess.run(consumer_cmd(run_id, sink, 0.0), timeout=300)  # Wait for it to finish (max 5 min).
    if second.returncode != 0:  # The restarted consumer itself failed.
        print(f"FAIL: restarted consumer exited with code {second.returncode}")
        return 1

    # Step 5: compare against Postgres.
    sink_count, sink_total, deliveries = sink_numbers(sink)
    passed = sink_count == pg_count and sink_total == pg_total  # CAREFUL: every row AND every paisa must match.
    report = {  # Saved as JSON so results can be quoted honestly later.
        "run_id": run_id,
        "postgres_rows": pg_count,
        "postgres_total_paise": pg_total,
        "rows_saved_when_killed": at_kill[0],
        "sink_rows_after_restart": sink_count,
        "sink_total_paise": sink_total,
        "deliveries_including_duplicates": deliveries,
        "duplicates_dropped": deliveries - sink_count,  # Re-sent messages that INSERT OR IGNORE threw away.
        "missing_rows": pg_count - sink_count,
        "passed": passed,
    }
    (out_dir / f"crash-test-{run_id}.json").write_text(json.dumps(report, indent=2))  # Save the report.
    print(json.dumps(report, indent=2))  # Show it too.
    # The verdict: the same number of rows AND the same money on both sides.
    print("PASS: no rows lost" if passed else "FAIL: rows or money missing")
    return 0 if passed else 1  # Exit code tells scripts and CI whether it passed.


if __name__ == "__main__":  # Runs only when started as a program.
    sys.exit(main())
