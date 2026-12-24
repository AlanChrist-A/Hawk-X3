"""hawk.chaos - Phase 6: Break the Bank (ARCHITECTURE.md section 10).

Files:
  stack.py      wipe and rebuild the Docker stack, build the jar, start the ledger and connector
  scenarios.py  every attack, one function each, with its own checks
  __main__.py   the command: `uv run hawk chaos`; runs every scenario and `hawk prove` after each
One rule: a scenario that crashes is a FAILED scenario, never a skipped one.
"""
