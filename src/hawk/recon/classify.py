"""classify.py - the reconciliation decision table (ARCHITECTURE.md 9.1), as one pure function.

What this file does: classify() looks at everything the three sources say about ONE RRN and
  returns (result, detail). result is MATCHED or one of the break types below.
Why a pure function (no database, no network): every row of the decision table can be tested in
  milliseconds (tests/recon/test_classify.py), and adding a break type is one rule here.

The table, in the order the rules are checked (the first rule that fits wins):
  any source has the RRN twice                          -> DUPLICATE
  ledger absent, switch SUCCESS                         -> MISSING_IN_LEDGER
  ledger absent, switch not SUCCESS, file has it        -> UNKNOWN_SETTLEMENT
  ledger absent, switch DELIVERING                      -> TIMING (inward still on its way to Hawk)
  ledger absent, nothing else says money moved          -> MATCHED (nothing happened anywhere)
  ledger FAILED/REVERSED, switch SUCCESS or file has it -> STATUS_MISMATCH
  ledger FAILED/REVERSED, no money anywhere             -> MATCHED (no money moved)
  ledger PENDING, switch not SUCCESS                    -> TIMING (the recovery worker is still deciding)
  ledger POSTED, switch absent or FAILED                -> MISSING_IN_NETWORK
  switch amount differs from ledger amount              -> AMOUNT_MISMATCH
  not in any file yet, still inside the window          -> TIMING (carried to the next cycle)
  not in any file, window passed                        -> MISSING_IN_SETTLEMENT
  file amount or direction differs from ledger          -> AMOUNT_MISMATCH
  ledger PENDING but network and file agree             -> TIMING (the ledger is catching up)
  everything agrees                                     -> MATCHED
Two rows are our own additions to the architecture's table: "ledger FAILED but the FILE has it"
  counts as STATUS_MISMATCH, and switch DELIVERING counts as TIMING.
On-us payments have no RRN and never reach this function: `hawk prove` checks them (Phase 6).
"""

from __future__ import annotations  # Modern type hints.

from dataclasses import dataclass  # Small read-only record classes.

GRACE_CYCLES = 1  # CHANGE ME: how many cycles a settled payment may arrive late before it is MISSING.
NO_MONEY = {"FAILED", "REVERSED"}  # Ledger states where, in the end, no money moved.


@dataclass(frozen=True)
# What OUR books say about a payment.
class LedgerRec:
    """What Hawk's payments table says."""
    type: str  # OUTWARD or INWARD (from OUR side).
    state: str  # PENDING, POSTED, FAILED, REVERSED or REFUNDED.
    amount_paise: int


@dataclass(frozen=True)
# What the network's log says about it.
class SwitchRec:
    """What the network's log says."""
    direction: str  # OUTWARD or INWARD.
    status: str  # SUCCESS, FAILED, VOIDED or DELIVERING.
    amount_paise: int | None  # None for a VOID of an RRN the switch never saw.
    expected_cycle: int | None  # First closed cycle whose cutoff is after this payment (None = no cycle closed since).


@dataclass(frozen=True)
# What the settlement file says about it.
class FileRec:
    """One line of a settlement file."""
    direction: str
    amount_paise: int
    cycle: int


# The heart of reconciliation: compare the three and give the difference a name.
def classify(ledger: list[LedgerRec], switch: list[SwitchRec], files: list[FileRec],
             latest_cycle: int) -> tuple[str, str]:
    """Applies the table above to ONE RRN. latest_cycle = newest settlement file imported (0 = none)."""
    # ---- Duplicates first: if any source repeats the RRN, nothing else can be trusted.
    if len(ledger) > 1 or len(switch) > 1 or len(files) > 1:
        return "DUPLICATE", f"seen {len(ledger)}x in ledger, {len(switch)}x in switch log, {len(files)}x in files"
    led = ledger[0] if ledger else None  # At most one of each now.
    # The normal case has at most one of each.
    sw = switch[0] if switch else None
    fl = files[0] if files else None
    sw_ok = sw is not None and sw.status == "SUCCESS"  # The network says money moved.
    # A short sentence with all three opinions, for the person who will look into it.
    said = (f"ledger={led.state if led else 'absent'}, switch={sw.status if sw else 'absent'}, "
            f"file={'cycle ' + str(fl.cycle) if fl else 'absent'}")  # Plain words for the break's detail.

    # ---- Hawk has no record of it.
    if led is None:
        # We have no such payment. Who does?
        if sw_ok:
            return "MISSING_IN_LEDGER", said + ": the network moved money Hawk never recorded"
        if fl is not None:
            return "UNKNOWN_SETTLEMENT", said + ": settled, but nobody has a successful payment"
        if sw is not None and sw.status == "DELIVERING":
            return "TIMING", said + ": inward payment still being delivered to Hawk"
        return "MATCHED", said + ": no money moved anywhere"

    # ---- Hawk says no money moved.
    if led.state in NO_MONEY:
        if sw_ok or fl is not None:
            return "STATUS_MISMATCH", said + ": Hawk says no money moved, another source says it did"
        return "MATCHED", said + ": no money moved"

    # ---- Hawk says money moved, or is still deciding (PENDING).
    if not sw_ok:
        # Our books are still waiting.
        if led.state == "PENDING":
            return "TIMING", said + ": payment still PENDING, recovery is deciding"
        return "MISSING_IN_NETWORK", said + ": Hawk posted it, the network has no successful payment"
    # From here on we do have the payment: compare the amounts.
    if sw.amount_paise != led.amount_paise:
        return "AMOUNT_MISMATCH", said + f": ledger {led.amount_paise} vs switch {sw.amount_paise} paise"
    # It is in our books, but not in any file.
    if fl is None:
        # Inside the window = it may still come in a later file.
        if sw.expected_cycle is None or latest_cycle < sw.expected_cycle + GRACE_CYCLES:
            return "TIMING", said + ": not settled yet, still inside the window"
        return "MISSING_IN_SETTLEMENT", said + f": expected in cycle {sw.expected_cycle}, still missing after cycle {latest_cycle}"
    # It is in the file, but with a wrong amount or direction.
    if fl.amount_paise != led.amount_paise or fl.direction != led.type:
        return "AMOUNT_MISMATCH", said + f": ledger {led.type} {led.amount_paise} vs file {fl.direction} {fl.amount_paise} paise"
    if led.state == "PENDING":
        return "TIMING", said + ": network and file agree, ledger still PENDING"
    return "MATCHED", said
