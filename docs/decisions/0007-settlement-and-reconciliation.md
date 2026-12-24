# 0007: Settlement and three-way reconciliation

**Date:** Dec 4, 2026. **Status:** accepted. **Phase:** 5.

## Context

Up to Phase 4, Hawk trusted itself. A real bank cannot. At the end of every cycle the payment network sends a **settlement file** that says what really moved between banks. Hawk has to:
- compare that file with its own books and the network's log
- find every difference (a **break**)
- move only the money it can explain
- park the rest in suspense until a person decides what to do

This phase has to be measurable. The switch injects faults and keeps a hidden answer key, and the result is reported as precision and recall per break type.

## Decisions

| # | Decision | Why | Alternative not taken |
|---|---|---|---|
| 1 | Reconciliation is **Python with its own read-only login** (`hawk_recon`). It asks the ledger for journals over HTTP. | The checker must not share code or write rights with what it checks. A bug in the ledger cannot hide itself in the checker. | Java inside the ledger. That is simpler, but it fails the independence rule. |
| 2 | Recon tables live in a **separate `recon` schema** in the ledger database. | One Postgres keeps laptop RAM low. The schema and login still keep the two apart. | A separate database. It adds a cross-database join problem and more RAM. |
| 3 | **Files are signed** with HMAC-SHA256, and the signature is checked **before** parsing. | A changed byte or an outside sender is refused before any of it is trusted. | Checksums only. A checksum proves the file wasn't damaged, but not who sent it. |
| 4 | **Control totals** (count and sum) are checked before matching. | A file cut short is caught even if every line looks valid. | Match first, check later, which risks acting on half a file. |
| 5 | A file's **SHA-256 is its identity**. The same bytes import once. A different file for an already-imported cycle is refused. | A resent file must not double-count, and an altered resend must not silently replace the first one. | Using the cycle number alone, which would let a changed file sneak in. |
| 6 | The decision table is **one pure function** (`classify.py`). The first rule that fits wins. | Every row is tested in milliseconds, and a new break type is one rule. | Rules spread across SQL queries. |
| 7 | **Settlement clears only matched money.** The network's real net goes to 1000 RBI. Unmatched file money goes to **1900 Suspense**. | Clearing balances stay explainable (H11), and suspense shows exactly what still needs a person. | Posting the file's totals as they are, which would hide a wrong line inside the clearing accounts. |
| 8 | **Adjustments must touch 1900 Suspense**, need a 10+ character reason, and are idempotent by reference. | Corrections leave an audit trail and can never move customer money by the back door. | A free-form "any two accounts" correction. |
| 9 | Breaks are **one row per RRN** with states `OPEN → AUTO_CLEARED / ADJUSTED / WRITTEN_OFF`. `opened_at` never resets, so the age keeps counting. | Old breaks are the dangerous ones, and the age must survive a change of type, for example TIMING becoming MISSING_IN_SETTLEMENT. | A new row per run, which makes ageing a query across many rows. |
| 10 | **Window: 1 cycle of grace** (`GRACE_CYCLES`, CHANGE ME). | A line may arrive one cycle late (TIMING). After that it is MISSING_IN_SETTLEMENT. | No grace, which would turn every late line into a false alarm. |
| 11 | The **real-stack test** (`src/hawk/phase5/recon_test.py`) runs 3 cycles with 8 fault types × 2 per faulty cycle, and reads the manifest only **after** reconciliation. | It measures detection honestly, on real ledger and switch data. | Synthetic data only, which is fast but proves less (you chose the heavy level). |

## Study notes (read these before the explain-back)

**Settlement versus clearing.**
- Clearing is agreeing *what* is owed.
- Settlement is actually *moving* the money at the central bank.
- Between the two, Hawk holds money in two clearing accounts:
  - 2200: money we took from customers and owe the network.
  - 1200: money the network owes us for credits we already gave customers.

**Netting.** If we sent Rs 10,000 and received Rs 7,000, only Rs 3,000 leaves the bank. That is one payment instead of thousands. The settlement journal clears 2200 and 1200 in full and moves only the net at 1000 RBI.

**Three-way matching.** Each of the three sources can be wrong in its own way:
- The ledger might miss a payment.
- The network log might disagree with the ledger.
- The file might drop, change, duplicate or invent lines.

Matching all three by RRN tells you *which* source is wrong. That is what each break type names.

**Why suspense exists.** The money really moved at RBI, so the books must show it today. We don't yet know whose fault it is, so the difference sits in 1900 until a person:
- finds it (it auto-clears or is adjusted), or
- writes it off (DR 5100 Recon Loss or CR 4100 Recon Gain).

**Precision and recall.**
- Recall: of the faults we injected, how many we found.
- Precision: of the breaks we reported, how many were real.

A checker that flags everything has perfect recall and useless precision. A checker that flags nothing has perfect precision and zero recall. Both must be reported **per type**, because "95% overall" can hide a type that is never found.

**H11 (clearing explained).** After every run:
- the 2200 balance must equal the outward money not yet matched in a settled file
- 1200 must equal the inward money not yet matched
- 1900 must equal the unmatched file money minus what was adjusted away

If any of these is off by even one paisa, money is unexplained.

## Honest limits

- The HMAC key is a shared secret with a local default. Real networks use PKI or PGP and a secure file channel (SFTP). **CHANGE ME** `SETTLEMENT_HMAC_KEY`.
- The switch-log faults (`flip_*` and `phantom`) are simulated by editing the switch's own table. In reality they come from bugs or outages.
- `/internal/settlement/post` and `/internal/adjustments` have no authentication yet. Keep them on localhost.
- Each run reads the three sources one after another, not from one snapshot. A payment landing mid-run shows as TIMING and clears on the next run.
- There is one settlement cycle per close command. Real UPI runs several net cycles a day.
- The test needs a switch database with no earlier cycles, so a re-run needs a stack reset.
