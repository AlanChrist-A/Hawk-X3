"""test_classify.py - one test per row of the reconciliation decision table (ARCHITECTURE.md 9.1).

What it proves: classify() gives the right result for every combination the table lists,
  including the window rule (TIMING inside it, MISSING_IN_SETTLEMENT after it).
Run: uv run pytest tests/recon -q   (no Docker needed)
"""

import pytest

from hawk.recon.classify import FileRec, LedgerRec, SwitchRec, classify

# Short name, to keep the table below readable.
OUT = "OUTWARD"


def L(state="POSTED", amount=5000, type_=OUT):  # Shorthand: one ledger record.
    return [LedgerRec(type_, state, amount)]


def S(status="SUCCESS", amount=5000, expected=1, direction=OUT):  # One switch-log record.
    return [SwitchRec(direction, status, amount, expected)]


def F(amount=5000, cycle=1, direction=OUT):  # One settlement line.
    return [FileRec(direction, amount, cycle)]


@pytest.mark.parametrize("ledger, switch, files, latest, want", [
    # Posted | Success | Yes, same amount -> MATCHED
    (L(), S(), F(), 1, "MATCHED"),
    # Reversed or failed | Failed, voided or absent | No -> MATCHED (no money moved)
    (L("FAILED"), S("FAILED"), [], 1, "MATCHED"),
    (L("REVERSED"), S("VOIDED", None), [], 1, "MATCHED"),
    (L("REVERSED"), [], [], 1, "MATCHED"),
    # Posted or pending | Success | Not yet, within window -> TIMING
    (L(), S(expected=2), [], 1, "TIMING"),  # Its cycle is not even closed yet.
    (L(), S(expected=1), [], 1, "TIMING"),  # Its cycle closed, but one cycle of grace is allowed.
    (L(), S(expected=None), [], 1, "TIMING"),  # After the last cutoff.
    (L("PENDING"), S(), F(), 1, "TIMING"),  # Ledger catching up.
    (L("PENDING"), [], [], 1, "TIMING"),  # Recovery still deciding.
    # Posted | Success | Missing after window -> MISSING_IN_SETTLEMENT
    (L(), S(expected=1), [], 2, "MISSING_IN_SETTLEMENT"),
    # Posted | Absent or failed | Yes or no -> MISSING_IN_NETWORK
    (L(), [], [], 1, "MISSING_IN_NETWORK"),
    (L(), S("FAILED"), F(), 1, "MISSING_IN_NETWORK"),
    # Absent | Success | Yes or no -> MISSING_IN_LEDGER
    (L()[:0], S(), [], 1, "MISSING_IN_LEDGER"),
    ([], S(), F(), 1, "MISSING_IN_LEDGER"),
    # Absent | Absent | Yes -> UNKNOWN_SETTLEMENT
    ([], [], F(), 1, "UNKNOWN_SETTLEMENT"),
    # Posted | Success | Different amount -> AMOUNT_MISMATCH
    (L(), S(), F(amount=5137), 1, "AMOUNT_MISMATCH"),
    (L(), S(amount=4000), F(), 1, "AMOUNT_MISMATCH"),  # Switch disagrees too.
    (L(), S(), F(direction="INWARD"), 1, "AMOUNT_MISMATCH"),  # Money went the other way.
    # Reversed or failed | Success | Yes or no -> STATUS_MISMATCH
    (L("FAILED"), S(), [], 1, "STATUS_MISMATCH"),
    (L("REVERSED"), S(), F(), 1, "STATUS_MISMATCH"),
    (L("FAILED"), S("FAILED"), F(), 1, "STATUS_MISMATCH"),  # Our addition: settled although nobody says SUCCESS.
    # Same RRN twice in any source -> DUPLICATE
    (L(), S(), F() + F(), 1, "DUPLICATE"),
    (L(), S() + S(), F(), 1, "DUPLICATE"),
    # Nothing anywhere moved money -> MATCHED; inward still being delivered -> TIMING
    ([], S("FAILED"), [], 1, "MATCHED"),
    ([], S("DELIVERING", direction="INWARD"), [], 1, "TIMING"),
    # REFUNDED outward payments really moved money first, so they match like POSTED.
    (L("REFUNDED"), S(), F(), 1, "MATCHED"),
])
# One line of the table = one situation and the answer we expect.
def test_decision_table(ledger, switch, files, latest, want):
    result, detail = classify(ledger, switch, files, latest)
    assert result == want, detail  # On failure, show the plain-words detail.
    assert detail  # Every result explains itself.
