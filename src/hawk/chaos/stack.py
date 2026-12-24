"""stack.py - Break the Bank's stage crew: wipe the stack, rebuild it, build the jar, start the ledger.

What this file does:
  reset()          CAREFUL: `docker compose down`, then deletes the pgdata and kafkadata volumes
                   (ALL local test data: ledger, switch, recon, Kafka; since Phase 7 also the bronze files and
                   Spark's checkpoint in data/warehouse/bronze and data/lake; Spark's ivycache is kept),
                   then starts postgres, kafka, connect and switch again and waits until each answers. You chose this on Dec 5, 2026: every run starts from empty,
                   so results are reproducible and comparable.
  build_jar()      rebuilds the ledger jar if any ledger source file is newer than it.
  start_ledger()   starts the real ledger (Flyway builds V1..V7 on the empty database) with the
                   short recovery timeouts from Phase 3, then registers the Debezium connector.
Why a separate file: the scenarios (scenarios.py) only describe what goes wrong; this file
  owns the boring, careful setup every run needs.
Safe to change: the time limits (CHANGE ME).
"""

from __future__ import annotations  # Modern type hints.

import os  # Picks mvnw.cmd (Windows) or mvnw (Linux/Mac).
import subprocess  # Runs docker compose and Maven.
import time  # Waiting for services.
from datetime import datetime
from pathlib import Path

import httpx  # Health checks.
import psycopg  # Postgres health check.

import hawk.phase3.kill_test as phase3  # The ledger runner (start / hard kill / stop).
import hawk.phase4.kill_test as phase4  # Connector registration and healing.
from hawk.lake import runner as lake_runner  # Phase 7: wipe bronze together with the volumes.
from hawk.phase3.kill_test import JAR, LEDGER, SWITCH

ROOT = Path(__file__).resolve().parents[3]
COMPOSE = phase4.COMPOSE  # docker compose --env-file versions.env -f compose.yaml --profile core
SERVICES = ["postgres", "kafka", "connect", "switch"]  # Everything Break the Bank needs (no Spark yet).
PROJECT = ROOT.name.lower()  # Docker Compose names the project after the folder: "hawk-x3".
WIPE_VOLUMES = ["pgdata", "kafkadata"]  # CAREFUL: all ledger, switch, recon and Kafka data lives in these two.
READY_TIMEOUT = 300  # CHANGE ME: seconds allowed for the whole stack to answer after a reset.
OWNER_DSN = phase3.OWNER_DSN  # CAREFUL: local-only owner login, used ONLY to see whether Postgres is up.


# Runs a command and stops with its output if it fails.
def run(*cmd: str, cwd: Path = ROOT) -> None:
    """Runs a command and stops everything if it fails (its output is shown in the error)."""
    done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed:\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}")


# A ledger that is already running would spoil the test.
def ledger_already_running() -> bool:
    """True if something answers on the ledger's port. We never kill an unknown process; we stop instead."""
    try:
        httpx.get(f"{LEDGER}/v1/accounts/00000000-0000-0000-0000-000000000000", timeout=1)
        return True
    except httpx.HTTPError:
        return False


# Asks again and again until something is ready.
def wait_for(name: str, ready, timeout: float = READY_TIMEOUT) -> None:
    """Polls ready() until it returns True, or gives up with a clear message."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if ready():
                print(f"  {name} ready")
                return
        except Exception:  # noqa: BLE001 - still starting: any error just means "not yet".
            pass
        time.sleep(2)
    raise RuntimeError(f"{name} did not become ready in {timeout} s")


# Is our code newer than the Docker image? Then it must be built again.
def switch_image_stale() -> bool:
    """True when the switch image is missing or older than any file it is built from."""
    done = subprocess.run(["docker", "image", "inspect", f"{PROJECT}-switch", "--format", "{{.Created}}"],
                          capture_output=True, text=True)
    if done.returncode != 0:
        return True  # Never built on this machine.
    built = datetime.fromisoformat(done.stdout.strip()).timestamp()
    hawk = ROOT / "src" / "hawk"
    return max(p.stat().st_mtime for p in (hawk / "__init__.py", *(hawk / "switch").glob("*.*"))) > built


# CAREFUL: deletes Hawk's own test data. Only volumes with Hawk's label are touched.
def reset() -> None:
    """CAREFUL: deletes the Postgres and Kafka data volumes, then brings the stack back empty."""
    print("reset: docker compose down, delete the Postgres and Kafka volumes, then up")
    run(*COMPOSE, "down")
    # Phase 7: the bronze files and Spark's checkpoint belong to the Kafka and catalog data being wiped.
    # Kept alone they would point at offsets and tables that no longer exist.
    lake_runner.wipe()
    # Only the data volumes. `down -v` would also delete ivycache (Spark's downloaded jars), which
    # holds no test data and is slow to download again.
    for vol in WIPE_VOLUMES:
        names = subprocess.run(["docker", "volume", "ls", "-q", "--filter", f"label=com.docker.compose.volume={vol}",
                                "--filter", f"label=com.docker.compose.project={PROJECT}"],
                               capture_output=True, text=True, check=True).stdout.split()
        # Only the volumes found above.
        for name in names:
            run("docker", "volume", "rm", name)
    # Build the switch image only when its code changed. An unneeded build waits in Docker's one shared
    # builder behind other projects' builds (met Dec 22, 2026: 10 minutes of waiting for nothing).
    run(*COMPOSE, "up", "-d", *(["--build"] if switch_image_stale() else []), *SERVICES)
    # Wait for each service before going on.
    wait_for("postgres", lambda: psycopg.connect(OWNER_DSN, connect_timeout=2).close() is None)
    wait_for("switch", lambda: httpx.get(f"{SWITCH}/healthz", timeout=2).status_code == 200)
    wait_for("kafka connect", lambda: httpx.get("http://127.0.0.1:8083/", timeout=2).status_code == 200)
    wait_for("kafka", kafka_answers)


# Does Kafka answer?
def kafka_answers() -> bool:
    """True once Kafka hands out its topic list. Raises (meaning "not yet") while it is still starting.

    CAREFUL: after a hard kill, Kafka needs about 30 s before it answers again. Its old registration
    must first expire inside its own controller (the log shows DUPLICATE_BROKER_REGISTRATION until it
    does). "The container is running" is NOT the same as "Kafka answers".
    """
    from confluent_kafka.admin import AdminClient  # Only needed here.
    AdminClient({"bootstrap.servers": "127.0.0.1:29092"}).list_topics(timeout=3)
    return True


# Can Java really start this file? A build that was cut off leaves a broken one.
def runnable(jar: Path) -> bool:
    """
    True when the jar is Spring Boot's runnable jar (its manifest names the launcher).
    CAREFUL (met Dec 10, 2026): a build that fails half-way, for example because a running ledger keeps the
    jar locked on Windows, leaves a NEW but plain jar behind. Its date says "up to date", yet `java -jar`
    says "no main manifest attribute". So the date alone is not enough.
    """
    import zipfile  # Only needed here.
    try:
        with zipfile.ZipFile(jar) as z:
            return b"Main-Class: org.springframework.boot.loader" in z.read("META-INF/MANIFEST.MF")
    except (OSError, KeyError, zipfile.BadZipFile):
        return False


# Builds the ledger, but only if the source is newer than the last build.
def build_jar() -> None:
    """Rebuilds the ledger jar when any file under ledger/src/main (or the pom) is newer than the jar."""
    sources = [p for p in (ROOT / "ledger" / "src" / "main").rglob("*") if p.is_file()] + [ROOT / "ledger" / "pom.xml"]
    newest = max(p.stat().st_mtime for p in sources)
    if JAR.exists() and JAR.stat().st_mtime >= newest and runnable(JAR):
        print("jar is up to date")
        return
    print("building the ledger jar (tests are run separately: ledger\\mvnw.cmd clean test)")
    mvnw = "mvnw.cmd" if os.name == "nt" else "./mvnw"
    run(str(ROOT / "ledger" / mvnw) if os.name == "nt" else mvnw, "-q", "-DskipTests", "package", cwd=ROOT / "ledger")


START_AT = "7"  # CHANGE ME: the Flyway version a fresh Break the Bank starts at. V8 arrives mid-run (add_schema_field).


# Starts the ledger. A fresh bank begins with an older database version, so the upgrade can be tested.
def start_ledger(out: Path, fresh: bool = True) -> phase3.Ledger:
    """Starts the real ledger, then the outbox connector. On a fresh (wiped) stack, Flyway stops at
    START_AT (V1..V7), so the schema scenario can roll V8 out mid-run. CAREFUL: with --keep-data the
    database may already be past V7, so no target is set then (Flyway would refuse to go back)."""
    phase3.OUT = out  # Ledger logs go to this run's folder.
    phase4.OUT = out  # (and the Phase 4 helpers' logs too)
    ledger = phase3.Ledger([f"--spring.flyway.target={START_AT}"] if fresh else [])
    ledger.start()
    phase4.register_connector()  # Needs V5's publication and CDC login, which the ledger just created.
    return ledger
