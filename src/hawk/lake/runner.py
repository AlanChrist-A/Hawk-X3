"""runner.py - starts, watches and kills the Spark lakehouse jobs from the laptop (Phases 7-8).

What this file does:
  run_lake()         one catch-up run of bronze_job.py in the spark-lake container (Kafka -> bronze ->
                     silver -> gold -> quality checks); returns its summary.
  selftest()         the Spark validator's self-test, then the silver/gold self-test (scratch tables).
  start_lake()       the same catch-up run, but returns at once (the kill test watches and kills it).
  kill(name)         CAREFUL: `docker kill` = SIGKILL, no clean shutdown. Then checks it is really gone.
  checkpoint(layer)  which micro-batches Spark has STARTED (offsets/N) and FINISHED (commits/N), per layer.
  grant_audit_read() lets the judge's read-only login (hawk_audit) read the Iceberg catalog.
  wipe()             CAREFUL: deletes every lake table's files and Spark's checkpoints (chaos reset).
Why a separate runner: Spark lives in a container, the tests and the judge live on the laptop. This is
  the one place that knows the docker compose command line and the folder layout.
Folders (bind-mounted into the container, see compose.yaml):
  data/warehouse/<namespace>/...    Iceberg data + metadata files: bronze, silver, gold, quality (container: /warehouse)
  data/lake/checkpoints/<layer>/... Spark's checkpoints: bronze (Kafka position), silver (bronze position)
  data/lake/logs/<run>.log          the full Spark output of each run
Safe to change: the timeouts (CHANGE ME).
"""

from __future__ import annotations  # Modern type hints.

import json  # The LAKE_SUMMARY line.
import shutil  # wipe().
import subprocess  # docker compose.
import time  # Unique run names, waiting.
from pathlib import Path

import psycopg  # grant_audit_read().

# Folders and the docker compose command.
ROOT = Path(__file__).resolve().parents[3]
COMPOSE = ["docker", "compose", "--env-file", str(ROOT / "versions.env"), "-f", str(ROOT / "compose.yaml"),
           "--profile", "core", "--profile", "lake"]
LAKE = ROOT / "data" / "lake"
WAREHOUSE = ROOT / "data" / "warehouse"
CHECKPOINTS = LAKE / "checkpoints"  # One folder per streaming layer.
NAMESPACES = ["bronze", "silver", "gold", "quality", "selftest"]  # Folders under data/warehouse that wipe() clears.
PAUSE_FILE = LAKE / "pause.json"  # Written by bronze_job.py's test-only crash points.
LOGS = LAKE / "logs"
RUN_TIMEOUT = 900  # CHANGE ME: seconds one catch-up run may take before we call it stuck.
# CAREFUL: local-only owner login, used ONLY to grant hawk_audit read access to the catalog.
OWNER_CATALOG_DSN = "postgresql://hawk:hawk_local_only@127.0.0.1:5442/iceberg_catalog"


# Raised when a Spark run fails.
class LakeJobFailed(RuntimeError):
    """A Spark job ended with an error. The message says which log to read."""


# The complete docker command for one run.
def _command(name: str, job: list[str], env: dict[str, str]) -> list[str]:
    """docker compose run ... spark-lake <job>. -T = no terminal, --rm = remove the container after."""
    extra = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
    return [*COMPOSE, "run", "--rm", "-T", "--name", name, *extra, "spark-lake", *job]


# A new container name for every run.
def _new_name(kind: str) -> str:
    return f"hawk-{kind}-{time.strftime('%Y%m%d-%H%M%S')}"


# Finds the one line with the summary in the log.
def summary_of(log_text: str) -> dict | None:
    """The job's LAKE_SUMMARY line as a dict, or None if it never got that far."""
    for line in reversed(log_text.splitlines()):
        if line.startswith("LAKE_SUMMARY "):
            return json.loads(line[len("LAKE_SUMMARY "):])
    return None


# The operating system refused memory to Spark (not Java running out of heap: the Docker VM itself).
# Met Dec 10, 2026 when other projects' containers shared the same 3 GB WSL VM. See PHASE8_RESULTS.md.
VM_OUT_OF_MEMORY = "java.io.IOException: Cannot allocate memory"
MEMORY_RETRIES = 1  # CHANGE ME: how many times one catch-up may be retried after that error.


# Runs the lake job and waits for it.
def run_lake(env: dict[str, str] | None = None, timeout: float = RUN_TIMEOUT) -> dict:
    """One catch-up run, start to finish. Returns its summary; raises LakeJobFailed if Spark failed.
    A failed QUALITY check does not raise: it is in the summary (silver.quality_passed); the judge decides.

    If the Docker VM refused Spark memory, the run is retried (at most MEMORY_RETRIES times) and the summary
    says so in "memory_retries". That is safe ONLY because a catch-up after a crash replays without
    writing anything twice, which kill_spark_mid_batch proves at five crash points.
    CAREFUL: any other failure is never retried; it raises at once."""
    t0, retries = time.time(), []
    # Usually one round. A second one only if Docker had no memory left.
    while True:
        name = _new_name("lake")
        LOGS.mkdir(parents=True, exist_ok=True)
        grant_audit_read()  # Before: the first run creates the tables (default privileges cover them).
        done = subprocess.run(_command(name, [], env or {}), cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
        log = LOGS / f"{name}.log"
        log.write_text(done.stdout + "\n--- stderr ---\n" + done.stderr, encoding="utf-8")
        summary = summary_of(done.stdout)
        # It worked only if the program said so AND printed its summary.
        if done.returncode == 0 and summary is not None:
            break
        if VM_OUT_OF_MEMORY in done.stdout + done.stderr and len(retries) < MEMORY_RETRIES:
            print(f"lake run {name}: the Docker VM refused memory; retrying once (see {log})", flush=True)
            retries.append(str(log))
            time.sleep(10)  # Give the VM a moment to free page cache.
            continue
        raise LakeJobFailed(f"lake run {name} exited {done.returncode}; see {log}")
    grant_audit_read()  # After as well, in case the tables were made by an older run.
    summary.update(run=name, seconds=round(time.time() - t0, 1), log=str(log), memory_retries=retries)
    return summary


# Runs the job's own small test.
def selftest() -> tuple[bool, str]:
    """Spark's validator vs the agreed cases. Returns (passed, the table it printed)."""
    done = subprocess.run(_command(_new_name("selftest"), ["/work/src/hawk/lake/bronze_job.py", "--selftest"], {}),
                          cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=RUN_TIMEOUT)
    LOGS.mkdir(parents=True, exist_ok=True)
    (LOGS / "selftest-last.log").write_text(done.stdout + "\n--- stderr ---\n" + done.stderr, encoding="utf-8")
    table = "\n".join(line for line in done.stdout.splitlines()
                      if line.startswith(("  ok", "  DIFF", "SELFTEST", "SILVER SELFTEST")))
    passed = done.returncode == 0 and "SELFTEST PASSED" in done.stdout and "SILVER SELFTEST PASSED" in done.stdout
    return passed, table


# Starts a run without waiting, for the tests that kill it.
def start_lake(env: dict[str, str]) -> tuple[str, subprocess.Popen]:
    """Starts a catch-up run and returns at once: (container name, the docker compose process)."""
    name = _new_name("lake")
    LOGS.mkdir(parents=True, exist_ok=True)
    grant_audit_read()
    log = open(LOGS / f"{name}.log", "w", encoding="utf-8")  # noqa: SIM115 - the process writes to it while it runs.
    proc = subprocess.Popen(_command(name, [], env), cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    return name, proc


# Is this container still running?
def running(name: str) -> bool:
    """True while a container with this name exists and runs."""
    out = subprocess.run(["docker", "ps", "-q", "--filter", f"name=^{name}$"], capture_output=True, text=True)
    return bool(out.stdout.strip())


# Kills the container and makes sure it is gone.
def kill(name: str, proc: subprocess.Popen | None = None, timeout: float = 30) -> None:
    """CAREFUL: SIGKILL the container (no clean shutdown, like a power cut), then make sure it is gone."""
    subprocess.run(["docker", "kill", name], capture_output=True, text=True)
    deadline = time.time() + timeout
    while running(name):
        if time.time() > deadline:
            raise RuntimeError(f"{name} still runs {timeout} s after docker kill")
        time.sleep(0.5)
    if proc is not None:
        proc.wait(timeout)  # The docker compose run process on the laptop ends too.
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True)  # --rm may not run after a kill.


# Waits until the job has reached the chosen place.
def wait_for_pause(proc: subprocess.Popen, timeout: float = RUN_TIMEOUT) -> dict:
    """Waits until the job reaches its test crash point (pause.json appears). Returns the marker."""
    deadline = time.time() + timeout
    while not PAUSE_FILE.exists():
        if proc.poll() is not None:
            raise LakeJobFailed(f"the job ended (exit {proc.returncode}) before reaching its pause point")
        if time.time() > deadline:
            raise LakeJobFailed(f"no pause within {timeout} s")
        time.sleep(0.5)
    time.sleep(0.2)  # The marker is a tiny file; give the write a moment to finish.
    return json.loads(PAUSE_FILE.read_text())


# How far has Spark come? It writes one file per batch when it starts and one when it finishes.
def checkpoint(layer: str = "bronze") -> dict:
    """Highest micro-batch Spark has started (offsets/N) and finished (commits/N) in one layer's
    checkpoint ("bronze" or "silver"); -1 = none yet."""
    def top(folder: str) -> int:
        d = CHECKPOINTS / layer / folder
        nums = [int(p.name) for p in d.iterdir() if p.name.isdigit()] if d.exists() else []
        return max(nums, default=-1)
    return {"started": top("offsets"), "finished": top("commits")}


# Lets the judge read the catalog. Read, not write.
def grant_audit_read() -> None:
    """Lets hawk_audit (the judge's read-only login, V7) read Iceberg's catalog table. Safe to repeat.
    Skipped quietly if hawk_audit does not exist yet (the ledger's Flyway V7 creates it)."""
    with psycopg.connect(OWNER_CATALOG_DSN, autocommit=True) as db:
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = 'hawk_audit'").fetchone():
            return
        db.execute("GRANT CONNECT ON DATABASE iceberg_catalog TO hawk_audit")
        db.execute("GRANT USAGE ON SCHEMA public TO hawk_audit")
        db.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO hawk_audit")  # Tables that exist now...
        db.execute("ALTER DEFAULT PRIVILEGES FOR ROLE hawk IN SCHEMA public GRANT SELECT ON TABLES TO hawk_audit")  # ...and later.


# CAREFUL: deletes the local lake. It can be built again from Kafka.
def wipe() -> None:
    """CAREFUL: deletes every lake table's files and Spark's checkpoints. Only together with the Postgres
    volume (where the catalog lives) and Kafka's volume, as `hawk chaos` does; a half wipe breaks the stream."""
    for ns in NAMESPACES:
        shutil.rmtree(WAREHOUSE / ns, ignore_errors=True)
    shutil.rmtree(CHECKPOINTS, ignore_errors=True)
    PAUSE_FILE.unlink(missing_ok=True)
