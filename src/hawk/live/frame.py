"""frame.py - one "photo" of the running bank per second, for the Control Room (Phase 12).

What this file does: asks Postgres (read-only login) what is going on and returns one JSON-able dict.
Who uses it: app.py sends each frame to the browser and, during the drill, saves it for the public replay.
CAREFUL: frames of the drill are PUBLISHED with the demo. Put no secret and no real name in here.
"""

from __future__ import annotations

import statistics
import time

import psycopg

from hawk.live.bank import Bank

# Name -> SQL. Each result becomes one field of the frame. CHANGE ME: a new line here is a new field.
QUERIES = {
    "states": "SELECT state, count(*) AS n, coalesce(sum(amount_paise), 0)::bigint AS paise FROM payments GROUP BY state",
    "minute": "SELECT type, count(*) AS n, coalesce(sum(amount_paise), 0)::bigint AS paise FROM payments WHERE state = 'POSTED' AND created_at > now() - interval '60 seconds' GROUP BY type",
    "latest": """SELECT id::text, type, from_account::text AS src, to_account::text AS dst, amount_paise AS paise, state,
                 failure_reason AS why, extract(epoch FROM created_at)::float8 AS at, extract(epoch FROM updated_at)::float8 AS changed
                 FROM payments ORDER BY updated_at DESC LIMIT 14""",  # By change, so the board also sees old payments that just landed.
    # FILTER counts only the matching rows: debits and credits in one pass.
    "books": """SELECT coalesce(sum(amount_paise) FILTER (WHERE side = 'D'), 0)::bigint AS debits,
                coalesce(sum(amount_paise) FILTER (WHERE side = 'C'), 0)::bigint AS credits FROM ledger_entries""",
    # How many bytes of Postgres's log Debezium has not read yet.
    "cdc": "SELECT coalesce(max(pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn)), 0)::bigint AS bytes FROM pg_replication_slots",
    "worker": "SELECT scored, behind, coalesce(beat_at > now() - interval '6 seconds', false) AS alive FROM risk.worker",
    "breaks": "SELECT break_type AS type, state, count(*) AS n, extract(epoch FROM now() - min(opened_at))::float8 AS oldest_s FROM recon.breaks GROUP BY 1, 2 ORDER BY 1, 2",
    "alerts": """SELECT account_id::text AS account, score, reasons, extract(epoch FROM created_at)::float8 AS at,
                 extract(epoch FROM created_at - payment_at)::float8 AS seconds_to_detect,
                 blocked_at IS NOT NULL AND cleared_at IS NULL AS blocked, cleared_at IS NOT NULL AS cleared
                 FROM risk.alerts ORDER BY created_at DESC LIMIT 20""",
    # The money trail: every big link that touches an alerted account.
    "trail": """SELECT coalesce(from_account::text, 'outside') AS src, coalesce(to_account::text, 'outside') AS dst,
                sum(amount_paise)::bigint AS paise, count(*) AS n FROM payments
                WHERE state = 'POSTED' AND amount_paise >= 100000 AND (from_account IN (SELECT account_id FROM risk.alerts)
                      OR to_account IN (SELECT account_id FROM risk.alerts)) GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 40""",
}


def take(db: psycopg.Connection, bank: Bank) -> dict:
    # Unix time of this photo.
    f: dict = {"at": time.time()}
    for name, sql in QUERIES.items():
        # Ask, then turn every row into a dict: column name -> value.
        cur = db.execute(sql)
        columns = [c.name for c in cur.description]
        f[name] = [dict(zip(columns, row)) for row in cur.fetchall()]
    # These three always have exactly one row, so no list is needed.
    for one in ("books", "cdc", "worker"):
        f[one] = f[one][0]
    f["names"] = bank.names
    f["alerts"] = [a for a in f["alerts"] if a["account"] in bank.names]  # Not those of an earlier run.
    # Sort the times. The middle one is p50; the one at 99% is p99.
    took = sorted(bank.latency)
    f["p50_ms"] = round(statistics.median(took), 1) if took else None
    f["p99_ms"] = round(took[int(len(took) * 0.99)], 1) if took else None
    # From here on: things only the running program knows, not the database.
    f["sent"] = dict(bank.sent)
    f["events"] = list(bank.events)
    f["proof"] = bank.proof
    f["traffic"] = bank.traffic_on.is_set()
    f["rate"] = bank.rate
    # poll() is None = the program is still running.
    f["ledger_up"] = bank.ledger.proc is not None and bank.ledger.proc.poll() is None
    return f


def metrics(f: dict) -> str:
    """The same photo in Prometheus's text format (one "name{label} value" per line), for Grafana."""
    # {{ and }} print real curly brackets inside an f-string.
    lines = [f'hawk_payments_total{{state="{s["state"]}"}} {s["n"]}' for s in f["states"]]
    lines += [f'hawk_breaks{{type="{b["type"]}",state="{b["state"]}"}} {b["n"]}' for b in f["breaks"]]
    lines += [f'hawk_payment_latency_ms{{quantile="{q}"}} {f[k]}' for q, k in (("0.5", "p50_ms"), ("0.99", "p99_ms")) if f[k] is not None]
    # This one must always be 0. Grafana draws it as a line, so a single wrong paisa would be visible.
    lines += [f"hawk_debits_minus_credits_paise {f['books']['debits'] - f['books']['credits']}",
              f"hawk_cdc_lag_bytes {f['cdc']['bytes']}", f"hawk_risk_lag_messages {f['worker']['behind']}",
              f"hawk_risk_worker_up {int(f['worker']['alive'])}", f"hawk_alerts {len(f['alerts'])}"]
    return "\n".join(lines) + "\n"
