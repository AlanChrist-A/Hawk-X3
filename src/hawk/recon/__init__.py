"""hawk.recon - the reconciliation engine (Phase 5, ARCHITECTURE.md section 9).

Three independent records of the same money are compared by RRN:
  ledger (what Hawk believes)  +  switch log (what the network saw)  +  settlement file (what was paid).
Modules:
  fileformat.py  checks a settlement file before anything is trusted (signature, shape, control totals)
  classify.py    the decision table: one RRN's three records -> MATCHED or a break type
  engine.py      imports files, runs reconciliation, ages breaks, asks the ledger to post settlement
  __main__.py    the command line: uv run python -m hawk.recon --help
CAREFUL: this package must stay READ-ONLY towards the ledger. Its database login (hawk_recon)
  can only SELECT ledger tables; money changes are requested through the ledger's HTTP API.
"""
