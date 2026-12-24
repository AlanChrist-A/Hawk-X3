# Phase 5 Results: settlement and reconciliation

**Date:** Dec 4, 2026. **Result: passed.**

| Check | How to run it | Result |
|---|---|---|
| Java tests | `cd ledger`, then `.\mvnw.cmd clean test` | 106 of 106 pass: 98 from before + 8 new (4 recipe, 4 settlement/adjustment) |
| Python tests | `uv run pytest tests/switch tests/recon tests/phase4 -q` | 49 of 49 pass: 26 decision-table cases, 12 file checks, 8 switch tests, 3 verifier tests |
| Real-stack measurement | `uv run python -m hawk.phase5.recon_test` | Passed |

Decision and study notes: [0007](decisions/0007-settlement-and-reconciliation.md).

## 1. What was built

| Part | File | What it does |
|---|---|---|
| Schema | [`V6__settlement_and_recon.sql`](../ledger/src/main/resources/db/migration/V6__settlement_and_recon.sql) | Adds accounts 4100 and 5100, `settlement_postings`, `adjustments`, the `recon` schema, and the read-only `hawk_recon` login |
| Recipes | [`JournalRecipe.java`](../ledger/src/main/java/com/hawkx3/ledger/core/JournalRecipe.java) | `settlementCycle` clears only matched money, moves the real net at RBI and puts the rest in suspense. `adjustment` must touch 1900. |
| Ledger API | [`InternalReconController.java`](../ledger/src/main/java/com/hawkx3/ledger/api/InternalReconController.java), `SettlementService`, `AdjustmentService` | `POST /internal/settlement/post` and `POST /internal/adjustments`. Both are idempotent, return 409 on a clash, and require a reason for an adjustment. |
| Switch | [`src/hawk/switch/settlement.py`](../src/hawk/switch/settlement.py) | Closes a cycle in one transaction and writes a signed file. Injects 8 fault types into a hidden manifest. |
| File checks | [`src/hawk/recon/fileformat.py`](../src/hawk/recon/fileformat.py) | Checks size, name, ASCII, HMAC signature, header, every line and control totals, in that order |
| Decision table | [`src/hawk/recon/classify.py`](../src/hawk/recon/classify.py) | One pure function per RRN that returns MATCHED or a break type |
| Engine and CLI | [`src/hawk/recon/engine.py`](../src/hawk/recon/engine.py), [`__main__.py`](../src/hawk/recon/__main__.py) | The fetch, import, run and adjust commands, plus ageing. Bad files go to quarantine with a reason. |
| Measurement | [`src/hawk/phase5/recon_test.py`](../src/hawk/phase5/recon_test.py) | Runs 3 cycles of real traffic with faults, then measures precision and recall, file safety, an adjustment and H11 |

## 2. Done-when: measured on the real stack

**Traffic.**
- 3 rounds, each with 60 outward payments (8 of them declined) and 15 inward payments.
- The compose database also held earlier phases' payments. Cycle 1 settled and reconciled those as well, which is why it has 342 lines.

**Faults.**
- Cycles 1 and 2 each had 2 faults of all 8 types, so 32 faults in all.
- Cycle 3 was clean, so cycle 2's dropped lines ran past the 1-cycle window.

### Precision and recall per break type

| Break type | Fault injected | Injected | Reported | Precision | Recall |
|---|---|---:|---:|---:|---:|
| MISSING_IN_SETTLEMENT | line dropped from the file | 4 | 4 | 1.00 | 1.00 |
| TIMING | line delayed to the next cycle | 4 | 4 | 1.00 | 1.00 |
| AMOUNT_MISMATCH | line amount changed | 4 | 4 | 1.00 | 1.00 |
| DUPLICATE | line written twice | 4 | 4 | 1.00 | 1.00 |
| UNKNOWN_SETTLEMENT | invented line | 4 | 4 | 1.00 | 1.00 |
| MISSING_IN_NETWORK | switch log turned SUCCESS into FAILED | 4 | 4 | 1.00 | 1.00 |
| STATUS_MISMATCH | switch log turned a decline into SUCCESS | 4 | 4 | 1.00 | 1.00 |
| MISSING_IN_LEDGER | phantom inward payment that Hawk never received | 4 | 4 | 1.00 | 1.00 |

- **No breaks outside the manifest.** That covers about 530 real payments, including all earlier phases' data.
- All 4 delayed lines were TIMING in their own cycle and **AUTO_CLEARED** when they arrived one cycle later.
- At the end, 27 breaks are open. 13 of them are 2 cycles old and 14 are 1 cycle old.

**Why the scores are perfect, and what that does not prove.** Every fault here is clean: one fault per RRN, and the data is quiet before each close. Real files are messier, for example with partial amounts or reused RRNs. Phase 6 chaos adds noise.

### Settlement journals posted

| Cycle | File lines | File out / in (paise) | Matched out / in (paise) | Sent to suspense (paise) |
|---|---:|---|---|---:|
| 1 | 342 | 1,059,075 / 313,077 | 1,013,954 / 193,947 | -74,009 (more unexplained money came in than went out) |
| 2 | 71 | 523,870 / 162,475 | 412,973 / 128,025 | +76,447 |
| 3 | 69 | 571,905 / 180,270 | 571,905 / 180,270 | 0 (clean cycle) |

### File safety

| Attack | Result |
|---|---|
| The same file imported again | `ALREADY_IMPORTED`. Nothing was counted twice. |
| One byte changed in an amount | Rejected: "signature does not match" |
| File cut short by 100 bytes | Rejected: "file does not end with a newline (cut short?)" |
| A correctly signed, **different** file for cycle 1 | Rejected: "cycle 1 was already imported from a different file" |

Unit tests also cover a lying trailer, a removed line, decimal and negative amounts, a bad direction, a bad header, a non-ASCII look-alike character, the wrong key, a path-like file name and an oversized file.

### Adjustment

- One unknown outward line of 39,122 paise was written off as DR 5100 Recon Loss / CR 1900 Suspense, with a reason. Its break became `WRITTEN_OFF`.
- Sending the same request again returned `alreadyPosted: true`, and no second journal was written.

### H11: every paisa in the clearing accounts is explained

| Account | Balance (paise) | Unsettled payments + open breaks (paise) | Difference |
|---|---:|---:|---:|
| 2200 Outward Clearing | 83,055 | 83,055 | **0** |
| 1200 Inward Receivable | 46,542 | 46,542 | **0** |
| 1900 Suspense | -36,684 | -36,684 | **0** |

Check by hand: -74,009 (cycle 1) + 76,447 (cycle 2) + 0 (cycle 3) - 39,122 (write-off) = -36,684.

## 3. Failures met and fixed

1. **A leftover ledger from the Phase 4 kill test was still running** and locked the jar, so `mvn clean` failed. I stopped that process.
2. **The append-only test passed vacuously in one test order.** Row triggers fire only for rows that exist, and the `adjustments` table was empty, so the DELETE "worked" by touching nothing. The test now creates its own rows first.
3. **Found while designing (no run needed):**
   - A payment delayed in cycle 1 could have been given a second fault in cycle 2, which would have put two answers in the answer key. Now each RRN gets at most one fault across all cycles.
   - With autocommit off, psycopg's `transaction()` blocks would only have been savepoints inside a hidden transaction that never commits. The recon connection now uses autocommit, so each block is a real transaction.

## 4. Known limits

See decision 0007, "Honest limits". In short:
- The HMAC key is a shared local secret.
- The internal endpoints have no authentication.
- Each run reads the three sources one after another, not as one snapshot.
- There is one cycle per close.
- Re-running the measurement needs a fresh switch database:
  1. `docker compose --env-file versions.env --profile core down -v` (this **erases all local data**)
  2. bring the stack back up.

## 5. Your part

- Summary in your own words, a 60-second explain-back, and one rewrite without AI. `classify()` in `classify.py` is a good size.
- Explain-back topics:
  - What settlement and netting are, and why only the net moves at RBI.
  - Why reconciliation needs three sources, not two.
  - Why unmatched money goes to suspense instead of clearing.
  - Precision versus recall, and why each break type is measured separately.
  - Why the same file twice is harmless, but a different file for the same cycle is refused.
  - What H11 checks.
