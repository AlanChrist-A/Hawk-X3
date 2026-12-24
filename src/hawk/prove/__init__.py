"""hawk.prove - Phase 6: `hawk prove`, the final judge (ARCHITECTURE.md section 10).

Files:
  snapshot.py  plain records for everything being judged (no database code)
  sources.py   fills a Snapshot from Postgres (read-only login hawk_audit), the switch and Kafka
  checks.py    the 18 checks, each a pure function: Snapshot -> PASS / FAIL / SKIP
  __main__.py  the command: `uv run hawk prove`; exit 0 = proved, 1 = a check failed, 2 = a source is down
Rule: prove never reuses the ledger's or the recon engine's logic. It re-derives every number
  from raw rows, so a bug in what it judges cannot also hide in the judge.
"""
