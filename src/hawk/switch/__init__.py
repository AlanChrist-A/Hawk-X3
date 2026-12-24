"""UPI Switch Simulator: plays the national payment network and the other banks (Phase 3).

It keeps the network's own TRUTH in its own database (switch_sim). The ledger can never
read that database, so the ledger cannot "cheat": it must ask the switch over HTTP like a
real bank would. Run it with: uv run uvicorn hawk.switch.app:app --port 8090
"""
