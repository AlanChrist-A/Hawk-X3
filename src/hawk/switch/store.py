"""store.py - the switch's own record book (the network TRUTH), kept in Postgres.

What this file does: creates the switch_txns table and offers small functions to record
  payments, VOID references, and read the truth back.
Why it exists: the switch's answers must survive a switch restart, and they must be
  decided ATOMICALLY. Example: a late payment and a VOID for the same RRN can arrive at
  the same moment. The primary key on rrn lets Postgres pick exactly one winner.
Who uses it: app.py (the HTTP endpoints) and the switch tests.
What it uses: psycopg 3 (Postgres driver). One short connection per call keeps it simple;
  the switch handles a few hundred requests per test, not thousands per second.
Safe to change: add columns. CAREFUL with the ON CONFLICT clauses: they are what make
  "pay" and "VOID" safe to repeat and safe to race.
"""

from __future__ import annotations  # Lets type hints mention classes defined later in the file.

import psycopg  # Postgres driver.
from psycopg.rows import dict_row  # Makes each result row a dict like {"rrn": ..., "status": ...}.

from hawk.switch import settlement  # Phase 5: settlement cycles and files.

# The single table of network truth. "Direction" is from OUR bank's (Hawk's) point of view:
#   OUTWARD = a Hawk customer pays someone at another bank.
#   INWARD  = someone at another bank pays a Hawk customer (includes refunds of outward payments).
SCHEMA = """
CREATE TABLE IF NOT EXISTS switch_txns (
    rrn           TEXT        PRIMARY KEY,                     -- Network reference. One row per RRN, ever (the referee for races).
    direction     TEXT        NOT NULL CHECK (direction IN ('OUTWARD', 'INWARD')),
    payer         TEXT,                                        -- Who pays: a Hawk account id (outward) or an outside VPA (inward).
    payee         TEXT,                                        -- Who receives: an outside VPA (outward) or a Hawk account id (inward).
    amount_paise  BIGINT      CHECK (amount_paise IS NULL OR amount_paise > 0),  -- Whole paise. NULL only for a VOID of an unseen RRN.
    -- SUCCESS = money moved on the network. FAILED = it did not. VOIDED = the sender blocked
    -- this RRN forever before it ever arrived. DELIVERING = inward, still being handed to Hawk.
    status        TEXT        NOT NULL CHECK (status IN ('SUCCESS', 'FAILED', 'VOIDED', 'DELIVERING')),
    reason        TEXT,                                        -- Why FAILED or VOIDED, in plain words.
    original_rrn  TEXT        UNIQUE,                          -- For a refund: the outward RRN it returns. UNIQUE = one refund per payment.
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),          -- When the switch first saw this RRN.
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()           -- When its status last changed.
);
"""


# Everything the switch knows is in its own Postgres schema. Hawk's ledger cannot see it.
class Store:
    """Small wrapper around the switch_sim database."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn  # Connection string, e.g. postgresql://hawk_switch:...@postgres:5432/switch_sim

    # Opens a connection. Rows come back as dicts.
    def _connect(self) -> psycopg.Connection:
        # autocommit=True: every statement commits on its own. Each function below is ONE
        # statement (or a statement plus a read), so there is no half-finished state to roll back.
        return psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row)

    # Makes the tables if they are not there yet.
    def create_schema(self) -> None:
        """Creates the tables if they are missing. Safe to run on every start."""
        with self._connect() as conn:  # "with" closes the connection even if something fails.
            conn.execute(SCHEMA)
            conn.execute(settlement.SCHEMA)  # Phase 5: settlement cycles and the hidden fault manifest.

    # ---- Phase 5: settlement files ------------------------------------------------------

    # Close a settlement day (see settlement.py).
    def close_cycle(self, faults: dict[str, int], seed: int) -> dict:
        """Closes the next settlement cycle in ONE transaction (see settlement.py)."""
        # autocommit=False here on purpose: close_cycle() commits once, at the very end.
        with psycopg.connect(self.dsn, autocommit=False, row_factory=dict_row) as conn:
            return settlement.close_cycle(conn, faults, seed)

    # One stored file, or None.
    def settlement_file(self, cycle: int) -> dict | None:
        """One cycle's file (name and exact text), or None if that cycle is not closed."""
        with self._connect() as conn:
            return conn.execute("SELECT cycle, file_name, file_text, sha256 FROM settlement_cycles WHERE cycle = %s",
                                (cycle,)).fetchone()

    # A list of all files, without their text.
    def settlement_files(self) -> list[dict]:
        """Every closed cycle, without the file text."""
        with self._connect() as conn:
            return conn.execute("SELECT cycle, file_name, sha256, cutoff FROM settlement_cycles ORDER BY cycle").fetchall()

    # The answer key.
    def fault_manifest(self) -> list[dict]:
        """The hidden answer key. Only the Phase 5 measurement reads this, never reconciliation."""
        with self._connect() as conn:
            return conn.execute("SELECT * FROM fault_manifest ORDER BY cycle, rrn").fetchall()

    # One payment by its RRN.
    def get(self, rrn: str) -> dict | None:
        """One row of truth, or None if the switch never saw this RRN."""
        with self._connect() as conn:
            return conn.execute("SELECT * FROM switch_txns WHERE rrn = %s", (rrn,)).fetchone()

    # Saves an outward payment. If the RRN exists already, the first answer wins.
    def record_outward(self, rrn: str, payer: str, payee: str, amount_paise: int, status: str,
                       reason: str | None) -> dict:
        """
        Records an outward payment ONCE, then returns whatever row now owns this RRN.
        CAREFUL: ON CONFLICT DO NOTHING = if the RRN already exists (a retry, or a VOID that
        got there first), nothing changes and the EXISTING row is returned. So a payment can
        never be applied twice, and a late payment can never beat a VOID.
        """
        with self._connect() as conn:
            # ON CONFLICT DO NOTHING: two requests at the same moment still make only one row.
            conn.execute(
                """INSERT INTO switch_txns (rrn, direction, payer, payee, amount_paise, status, reason)
                   VALUES (%s, 'OUTWARD', %s, %s, %s, %s, %s)
                   ON CONFLICT (rrn) DO NOTHING""",
                (rrn, payer, payee, amount_paise, status, reason),
            )
            return conn.execute("SELECT * FROM switch_txns WHERE rrn = %s", (rrn,)).fetchone()  # The winner.

    # Cancels an RRN, but only if it was never accepted.
    def void(self, rrn: str) -> dict:
        """
        Blocks an RRN forever, unless a payment with it already exists. Returns the row that
        owns the RRN afterwards: VOIDED (we won or it was already voided), or the payment.
        """
        with self._connect() as conn:
            # If Hawk's payment never arrived, this makes a VOIDED row. A late copy then finds it and is refused.
            conn.execute(
                """INSERT INTO switch_txns (rrn, direction, status, reason)
                   VALUES (%s, 'OUTWARD', 'VOIDED', 'VOIDED_BY_SENDER')
                   ON CONFLICT (rrn) DO NOTHING""",  # CAREFUL: same referee as record_outward.
                (rrn,),
            )
            return conn.execute("SELECT * FROM switch_txns WHERE rrn = %s", (rrn,)).fetchone()

    # A new inward payment that still has to be delivered.
    def add_inward(self, rrn: str, payer: str, payee: str, amount_paise: int, original_rrn: str | None) -> None:
        """Records an inward payment that still has to be delivered to Hawk."""
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO switch_txns (rrn, direction, payer, payee, amount_paise, status, original_rrn)
                   VALUES (%s, 'INWARD', %s, %s, %s, 'DELIVERING', %s)""",
                (rrn, payer, payee, amount_paise, original_rrn),
            )  # The UNIQUE original_rrn raises an error for a second refund of the same payment.

    # Inward payments the ledger has not answered yet.
    def undelivered(self, limit: int = 50) -> list[dict]:
        """Inward payments Hawk has not answered yet, oldest first."""
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM switch_txns WHERE status = 'DELIVERING' ORDER BY created_at LIMIT %s", (limit,)
            ).fetchall()

    # The ledger has answered: write down the result.
    def finish_inward(self, rrn: str, status: str, reason: str | None) -> None:
        """Saves Hawk's final answer for an inward payment (SUCCESS or FAILED)."""
        with self._connect() as conn:
            conn.execute(
                """UPDATE switch_txns SET status = %s, reason = %s, updated_at = now()
                   WHERE rrn = %s AND status = 'DELIVERING'""",  # Only once: a final answer never changes.
                (status, reason, rrn),
            )

    # All rows, for the judge.
    def truth(self) -> list[dict]:
        """Every row, for `hawk prove` and the tests. Never used by the ledger."""
        with self._connect() as conn:
            return conn.execute("SELECT * FROM switch_txns ORDER BY created_at, rrn").fetchall()
