"""test_fileformat.py - the settlement file checks (ARCHITECTURE.md 9.2, rule 3) without Docker.

What it proves: a good file passes; a changed byte, a cut-short file, wrong control totals (even
  when correctly re-signed), a bad name, a bad amount, non-ASCII text and a too-large file are all
  refused with a reason. A duplicate line is NOT corruption: it is a break for reconciliation.
Files are built with the switch's own writer (src/hawk/switch/settlement.py), like the real flow.
Run: uv run pytest tests/recon -q
"""

import hashlib

import pytest

from hawk.recon import fileformat
from hawk.recon.fileformat import CorruptFile, parse_file
from hawk.switch.settlement import render, sign

# One correct file with two lines.
NAME = "HAWK_SETTLE_0003.csv"
CUTOFF = "2026-12-04T10:00:00+00:00"
LINES = [("HK0001", "OUTWARD", 5000), ("SW0002", "INWARD", 1200)]


# The correct file as bytes.
def good() -> bytes:
    return render(3, CUTOFF, LINES).encode()


# Signs a changed file again with the right key. So we can test the other checks too.
def resign(body: str) -> bytes:
    """Re-signs a changed body, as a sender with the real key would (tests the checks AFTER the signature)."""
    return (body + f"SIGNATURE,hmac-sha256={sign(body)}\n").encode()


# The file without its signature.
def body_of(raw: bytes) -> str:
    text = raw.decode()
    return text[: text.rindex("SIGNATURE,")]  # Everything above the signature line.


# The good file is read correctly.
def test_good_file_passes():
    f = parse_file(NAME, good())
    assert (f.cycle, len(f.lines), f.total_paise) == (3, 2, 6200)
    assert f.sha256 == hashlib.sha256(good()).hexdigest()
    assert f.lines[1].direction == "INWARD"


# Two equal lines are a business problem, not a broken file. They must get through and be found later.
def test_duplicate_line_is_not_corruption():
    f = parse_file(NAME, render(3, CUTOFF, LINES + [LINES[0]]).encode())
    assert [ln.rrn for ln in f.lines].count("HK0001") == 2  # Reconciliation will call it DUPLICATE.


@pytest.mark.parametrize("make_bad, reason", [
    (lambda: good().replace(b"5000", b"5001"), "signature"),  # One changed byte.
    (lambda: good()[:-80], "newline|SIGNATURE|signature"),  # Cut short.
    (lambda: resign(body_of(good()).replace("sum=6200", "sum=6300")), "control totals"),  # Lying trailer.
    (lambda: resign(body_of(good()).replace("HK0001,OUTWARD,5000\n", "")), "control totals"),  # A line removed.
    (lambda: resign(body_of(good()).replace("5000", "50.00")), "bad amount"),  # Not whole paise.
    (lambda: resign(body_of(good()).replace("5000", "-5000")), "bad amount"),
    (lambda: resign(body_of(good()).replace("OUTWARD", "SIDEWAYS")), "bad direction"),
    (lambda: resign(body_of(good()).replace("HAWKSETTLE,v1", "HAWKSETTLE,v9")), "bad header"),
    (lambda: good().replace(b"HK0001", "HKØ001".encode()), "ASCII"),  # Look-alike character.
])
# Each kind of damage must be refused, for the right reason.
def test_bad_files_are_refused(make_bad, reason):
    with pytest.raises(CorruptFile, match=reason):
        parse_file(NAME, make_bad())


# Wrong name, wrong key, too large.
def test_wrong_key_and_bad_name_and_size(monkeypatch):
    with pytest.raises(CorruptFile, match="file name"):
        parse_file("../../etc/passwd", good())
    monkeypatch.setattr(fileformat, "HMAC_KEY", b"someone-else")  # A sender without our key.
    with pytest.raises(CorruptFile, match="signature"):
        parse_file(NAME, good())
    # Make the limit tiny, instead of building a huge file.
    monkeypatch.setattr(fileformat, "MAX_BYTES", 10)
    with pytest.raises(CorruptFile, match="too large"):
        parse_file(NAME, good())
