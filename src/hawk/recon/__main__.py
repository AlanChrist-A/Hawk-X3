"""__main__.py - the reconciliation command line.

Commands (run from the repository root, with the compose stack and the ledger running):
  uv run python -m hawk.recon fetch             download new settlement files from the switch into the inbox
  uv run python -m hawk.recon import            check and import every file in the inbox
  uv run python -m hawk.recon run               reconcile, age breaks, ask the ledger to post settlement
  uv run python -m hawk.recon breaks            list OPEN breaks with their age
  uv run python -m hawk.recon adjust RRN --debit 5100 --credit 1900 --amount 500 --reason "..." [--write-off]
The inbox flow (a simple "secure file import"):
  .local/settlement/inbox/     new files wait here
  .local/settlement/archive/   accepted (or already imported) files move here
  .local/settlement/rejected/  corrupt files move here, next to a .reason.txt saying why
Safe to change: the folder (CHANGE ME below).
"""

from __future__ import annotations  # Modern type hints.

import argparse  # Command-line parsing.
import json  # Pretty output.
import re  # Checks file names from the switch.
import shutil  # Moves files between folders.
from pathlib import Path  # File paths.

import httpx  # Downloads files from the switch.

from hawk.recon import engine  # The actual work.
from hawk.recon.fileformat import CorruptFile

ROOT = Path(".local/settlement")  # CHANGE ME: where settlement files live on this laptop.
# inbox = new files, archive = imported files, rejected = files we refused.
INBOX, ARCHIVE, REJECTED = ROOT / "inbox", ROOT / "archive", ROOT / "rejected"
# CAREFUL: the switch is another company's system, so its file names are untrusted input. Only names the
# switch really makes are allowed: a name like "../../x" would otherwise write outside the inbox.
SAFE_NAME = re.compile(r"HAWK_SETTLE_\d{4,}\.csv")


# Download files we do not have yet.
def fetch() -> list[str]:
    """Downloads every closed cycle's file that is not already in a folder here."""
    for d in (INBOX, ARCHIVE, REJECTED):
        d.mkdir(parents=True, exist_ok=True)  # Create folders on first use.
    got = []
    # Ask the switch for its list of files.
    for f in httpx.get(f"{engine.SWITCH_URL}/sim/settlement/files", timeout=30).raise_for_status().json():
        name, cycle = f["file_name"], int(f["cycle"])  # int(): the cycle goes into a URL below.
        if not SAFE_NAME.fullmatch(name):
            raise ValueError(f"the switch sent an unsafe settlement file name: {name!r}")
        # Have we seen it already, in any of the three folders? Then skip it.
        if any((d / name).exists() for d in (INBOX, ARCHIVE, REJECTED)):
            continue  # Already downloaded before.
        raw = httpx.get(f"{engine.SWITCH_URL}/sim/settlement/files/{cycle}", timeout=30).raise_for_status().content
        (INBOX / name).write_bytes(raw)  # Exact bytes: the signature covers them.
        got.append(name)
    return got


# Check each file and put it into the database.
def import_inbox() -> list[dict]:
    """Imports every inbox file, oldest cycle first, and moves each one out of the inbox."""
    out = []
    with engine.connect() as db:
        for path in sorted(INBOX.glob("*")):  # Names contain the cycle number, so sorted = cycle order.
            # A bad file goes to "rejected" with the reason next to it. It never stops the good ones.
            try:
                result = engine.import_file(db, path.name, path.read_bytes())
                shutil.move(path, ARCHIVE / path.name)
            except (CorruptFile, ValueError) as e:  # Refused: quarantine it with the reason.
                result = f"REJECTED: {e}"
                shutil.move(path, REJECTED / path.name)
                (REJECTED / (path.name + ".reason.txt")).write_text(str(e) + "\n")
            out.append({"file": path.name, "result": result})
    return out


# The commands you can type.
def main(argv: list[str] | None = None) -> None:
    """argv = the words after the command (None = the real command line). Phase 6: `hawk recon` passes them in."""
    p = argparse.ArgumentParser(prog="hawk.recon", description="Hawk X3 reconciliation (Phase 5)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch", help="download new settlement files from the switch")
    sub.add_parser("import", help="check and import inbox files")
    sub.add_parser("run", help="reconcile and post settlement")
    sub.add_parser("breaks", help="list open breaks with their age")
    # adjust needs all details, because a person corrects the books here.
    a = sub.add_parser("adjust", help="fix one break with an adjustment journal")
    a.add_argument("rrn")
    a.add_argument("--debit", required=True, help="system account code, e.g. 5100")
    a.add_argument("--credit", required=True, help="system account code, e.g. 1900")
    a.add_argument("--amount", required=True, type=int, help="paise")
    a.add_argument("--reason", required=True, help="why (10+ characters)")
    a.add_argument("--write-off", action="store_true", help="mark the break WRITTEN_OFF instead of ADJUSTED")
    args = p.parse_args(argv)

    # Run the chosen command.
    if args.cmd == "fetch":
        result = fetch()
    elif args.cmd == "import":
        result = import_inbox()
    elif args.cmd == "run":
        with engine.connect() as db:
            result = engine.run(db)
    elif args.cmd == "breaks":
        with engine.connect() as db:
            result = engine.ageing(db)
    else:
        with engine.connect() as db:
            result = engine.adjust(db, args.rrn, args.debit, args.credit, args.amount, args.reason, args.write_off)
    print(json.dumps(result, indent=2, default=str))  # default=str prints times and durations.


if __name__ == "__main__":
    main()
