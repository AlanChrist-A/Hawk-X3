"""fileformat.py - checks a settlement file BEFORE any of it is trusted (ARCHITECTURE.md 9.2, rule 3).

What this file does: parse_file(name, raw_bytes) returns a clean SettlementFile, or raises
  CorruptFile with a plain reason. The checks, in order (cheapest and most important first):
    1. Size limit and file name pattern     (a 2 GB file or "../../etc/passwd" never gets further)
    2. Plain ASCII text                     (no hidden characters that look like digits)
    3. SIGNATURE line: HMAC-SHA256          (the file came from the switch and nobody changed a byte)
    4. Header: format version, cycle, cutoff
    5. Every line: RRN shape, direction, whole positive paise
    6. TRAILER control totals: line count and sum must match the lines   (a cut-short file fails here)
Why it is written separately from the switch's writer (src/hawk/switch/settlement.py): a checker
  must not share code with what it checks, or one bug would hide itself in both.
Safe to change: limits marked CHANGE ME. CAREFUL: keep the signature check BEFORE parsing, and
  compare signatures with hmac.compare_digest (constant time), never with ==.
"""

from __future__ import annotations  # Modern type hints.

import hashlib  # SHA-256 fingerprint and HMAC's hash function.
import hmac  # Keyed signatures.
import os  # Reads the shared key.
import re  # Patterns for names, RRNs and amounts.
from dataclasses import dataclass  # Small read-only record classes.
from datetime import datetime  # The cutoff time.

# CAREFUL: must equal the switch's SETTLEMENT_HMAC_KEY. CHANGE ME anywhere except this laptop.
HMAC_KEY = os.environ.get("SETTLEMENT_HMAC_KEY", "settlement_local_only").encode()
MAX_BYTES = 5 * 1024 * 1024  # CHANGE ME: largest file accepted (5 MB is ~100,000 lines).
NAME_RE = re.compile(r"HAWK_SETTLE_\d{4}\.csv")  # Exact name shape; no folders, no tricks.
RRN_RE = re.compile(r"[A-Z0-9]{1,40}")  # RRNs are 1-40 upper-case letters and digits.
AMOUNT_RE = re.compile(r"[1-9][0-9]{0,15}")  # Whole paise above zero, no sign, no leading zeros, no decimals.


# Raised when anything at all is wrong with the file.
class CorruptFile(Exception):
    """The file failed a check. Nothing from it may be used."""


@dataclass(frozen=True)
# One payment line of the file.
class Line:
    """One settled payment line."""
    line_no: int  # Position in the file (1 = first payment line).
    rrn: str  # Network reference number.
    direction: str  # OUTWARD = we paid; INWARD = we received.
    amount_paise: int  # Whole paise.


@dataclass(frozen=True)
# A file that passed every check.
class SettlementFile:
    """A file that passed every check."""
    name: str  # e.g. HAWK_SETTLE_0003.csv
    sha256: str  # Fingerprint of the exact bytes (blocks double imports).
    cycle: int  # Which cycle it settles.
    cutoff: datetime  # Network time the cycle closed.
    lines: tuple[Line, ...]  # The payment lines, in file order.

    @property
    # The sum of all lines.
    def total_paise(self) -> int:
        """Sum of all lines (equals the trailer's sum)."""
        return sum(ln.amount_paise for ln in self.lines)


# CAREFUL: checks everything BEFORE anything is imported. Half a file is worse than none.
def parse_file(name: str, raw: bytes) -> SettlementFile:
    """Runs every check in order. Returns the clean file or raises CorruptFile."""
    # ---- 1. Size and name.
    if len(raw) > MAX_BYTES:
        raise CorruptFile(f"file too large: {len(raw)} bytes")
    # A strange name could point outside our folder.
    if not NAME_RE.fullmatch(name):
        raise CorruptFile(f"unexpected file name: {name!r}")
    # ---- 2. Plain ASCII only.
    try:
        # Only plain ASCII text is allowed.
        text = raw.decode("ascii")
    except UnicodeDecodeError as e:
        raise CorruptFile("file is not plain ASCII text") from e
    if not text.endswith("\n"):  # A file cut short usually loses its final newline too.
        raise CorruptFile("file does not end with a newline (cut short?)")
    # ---- 3. Signature: the LAST line signs every byte before it.
    body, _, sig_line = text[:-1].rpartition("\n")  # Split off the last line.
    body += "\n"  # The signed body ends with the trailer's newline.
    # The last line must be the signature.
    if not sig_line.startswith("SIGNATURE,hmac-sha256="):
        raise CorruptFile("missing SIGNATURE line")
    claimed = sig_line.removeprefix("SIGNATURE,hmac-sha256=")
    # Calculate the signature ourselves. If it differs, somebody changed the file.
    expected = hmac.new(HMAC_KEY, body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(claimed, expected):  # CAREFUL: constant-time compare.
        raise CorruptFile("signature does not match (file changed, or wrong sender)")
    # ---- 4. Header and column names.
    rows = body.splitlines()  # Without the newline characters.
    # At least header, column names and trailer.
    if len(rows) < 3:
        raise CorruptFile("too few lines")
    # Check the header.
    header = rows[0].split(",")
    if len(header) != 4 or header[0] != "HAWKSETTLE" or header[1] != "v1":
        raise CorruptFile("bad header (expected HAWKSETTLE,v1,cycle=..,cutoff=..)")
    # Read the cycle number and the closing time.
    try:
        cycle = int(header[2].removeprefix("cycle="))
        cutoff = datetime.fromisoformat(header[3].removeprefix("cutoff="))
    except ValueError as e:
        raise CorruptFile("bad cycle or cutoff in header") from e
    if cycle < 1 or cutoff.tzinfo is None:  # Cycles start at 1; times must say their time zone.
        raise CorruptFile("cycle must be >= 1 and cutoff must include a time zone")
    # The columns must be exactly these.
    if rows[1] != "rrn,direction,amount_paise":
        raise CorruptFile("bad column names")
    # ---- 5. Payment lines.
    lines: list[Line] = []
    for i, row in enumerate(rows[2:-1], start=1):  # Between the column names and the trailer.
        # Check each line: three fields, a valid RRN, a known direction, a whole number.
        parts = row.split(",")
        if len(parts) != 3:
            raise CorruptFile(f"line {i}: expected 3 fields")
        rrn, direction, amount = parts
        if not RRN_RE.fullmatch(rrn):
            raise CorruptFile(f"line {i}: bad RRN {rrn!r}")
        if direction not in ("OUTWARD", "INWARD"):
            raise CorruptFile(f"line {i}: bad direction {direction!r}")
        if not AMOUNT_RE.fullmatch(amount):
            raise CorruptFile(f"line {i}: bad amount {amount!r}")
        lines.append(Line(i, rrn, direction, int(amount)))
    # ---- 6. Control totals. CAREFUL: checked before anything is saved or matched.
    trailer = rows[-1].split(",")
    # The trailer says how many lines and how much money there should be.
    if len(trailer) != 3 or trailer[0] != "TRAILER":
        raise CorruptFile("missing TRAILER")
    try:
        want_count = int(trailer[1].removeprefix("count="))
        want_sum = int(trailer[2].removeprefix("sum="))
    except ValueError as e:
        raise CorruptFile("bad TRAILER numbers") from e
    # Count again. A file that was cut off is found here.
    if want_count != len(lines) or want_sum != sum(ln.amount_paise for ln in lines):
        raise CorruptFile(f"control totals differ: trailer {want_count}/{want_sum}, "
                          f"lines {len(lines)}/{sum(ln.amount_paise for ln in lines)}")
    sha = hashlib.sha256(raw).hexdigest()  # Fingerprint of the exact bytes received.
    return SettlementFile(name, sha, cycle, cutoff, tuple(lines))
