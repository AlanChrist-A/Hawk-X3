"""cli.py - the `hawk` command: one launcher for the tools people run by hand.

Usage (from the repository root):
  uv run hawk prove [...]     the final judge (src/hawk/prove)
  uv run hawk chaos [...]     Break the Bank: every chaos scenario, judged by prove (src/hawk/chaos)
  uv run hawk recon <cmd>     reconciliation: fetch, import, run, breaks, adjust (src/hawk/recon)
  uv run hawk lake <job>      Phase 7 lakehouse: bronze, selftest, show (src/hawk/lake)
  uv run hawk risk <job>      Phases 9-12 mule detection: lock, rules, compare (src/hawk/risk)
  uv run hawk live            Phase 12: the running bank with its Control Room (src/hawk/live)
How it works: pyproject.toml's [project.scripts] turns `hawk` into a command that calls main()
  below. main() passes everything after the first word to that tool's own main().
Safe to change: add a tool = add one line to TOOLS.
"""

from __future__ import annotations  # Modern type hints.

import importlib  # Loads a tool only when it is asked for (Kafka libraries are slow to import).
import sys  # The words typed after `hawk`, and the exit code.

TOOLS = {  # word -> module whose main(argv) runs it.
    "prove": "hawk.prove.__main__",
    "chaos": "hawk.chaos.__main__",
    "recon": "hawk.recon.__main__",
    "lake": "hawk.lake.__main__",  # Phase 7: Spark + Iceberg bronze.
    "live": "hawk.live.__main__",  # Phase 12: the running bank and its Control Room.
    "risk": "hawk.risk.__main__",  # Phases 9-12: money-mule detection.
}


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in TOOLS:
        print(f"usage: hawk {{{','.join(TOOLS)}}} [options]   (add --help after a tool for its options)")
        sys.exit(2)
    tool = importlib.import_module(TOOLS[sys.argv[1]])
    sys.exit(tool.main(sys.argv[2:]) or 0)  # None (recon) counts as success.
