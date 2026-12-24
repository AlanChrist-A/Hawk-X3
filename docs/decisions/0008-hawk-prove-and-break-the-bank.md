# 0008: `hawk prove` and Break the Bank

**Date:** Dec 5, 2026. **Status:** accepted. **Phase:** 6.

## Context

Phases 1-5 each proved their own part with their own test. Nothing yet answered the question a bank auditor asks: *after everything that went wrong, is every paisa still right?* Phase 6 builds two things:

- `hawk prove`, a judge that checks the whole bank at once and exits with an error if anything disagrees.
- Break the Bank (`hawk chaos`), one command that attacks the running bank in every way built so far and runs the judge after each attack.

The plan's rule for this phase: **a checker that cannot fail proves nothing.** So the judge is itself tested by corrupting data on purpose.

## Decisions

### 1. The judge cannot write (new login `hawk_audit`, migration V7)

`hawk prove` logs in as `hawk_audit`. It can SELECT every table and has no INSERT, UPDATE, DELETE or TRUNCATE right anywhere. `AuditLoginTest` checks this for every table that exists.

**Why:** a judge that can change the evidence makes every "PASSED" worthless. Compare the three logins:

| Login | Writes |
|---|---|
| `hawk_ledger` | the books |
| `hawk_recon` | only its own `recon` tables |
| `hawk_audit` | nothing |

New tables are **not** granted automatically (no default privileges). A future phase must grant SELECT by hand. If it forgets, prove fails with "permission denied", which is loud and safe.

### 2. Checks are pure functions over a snapshot

`sources.py` loads everything into plain records (a `Snapshot`). `checks.py` holds 18 functions, one per check, each taking a Snapshot and returning PASS, FAIL or SKIP.

**Why:** a test can build a tiny bank by hand, break exactly one thing, and see the right check fail, in under a second with no Docker. 26 such corruptions are tested.

**Cost:** the whole ledger is loaded into memory. That is fine up to about a million rows. Past that, checks would move into SQL.

### 3. The judge re-derives everything; it never reuses the code it judges

prove never calls the ledger's Java code or the recon engine's `classify()`. For example, P16 and P17 recompute "cleanly matched" from scratch, with a simpler rule than the decision table: one line, one payment, money moved, SUCCESS on the network, same direction and amount everywhere.

**Why:** if prove reused `classify()`, a bug in `classify()` would hide in both places at once. Two independent derivations that agree are strong evidence. Two copies of one derivation agreeing prove nothing.

### 4. One consistent picture

- All Postgres tables are read in **one** `REPEATABLE READ, READ ONLY` transaction, so they all show the same instant.
- The switch's log is read next, then Kafka. Kafka can only be *ahead* of Postgres, because an event is published after its row commits. Events newer than the picture are checked against the live outbox and left out, so a busy system cannot cause a false "invented event".
- P14 fails if anything is still in flight (a PENDING payment or a DELIVERING inward). Judging money mid-flight would give false alarms, so `--wait-quiet` waits first.

### 5. An unread source is not a pass

- Exit code 2 means a source could not be read.
- `--skip kafka` must be asked for explicitly. Skipped checks print SKIP, and the chaos runner treats a SKIP as "not proved".
- A check that crashes counts as FAIL.

### 6. H11 widened to every system account (P17)

Phase 5 checked 2200, 1200 and 1900. P17 explains **every** system account's balance as a list of named items:

| Account | Its balance must equal |
|---|---|
| 2200 Outward Clearing | outward payments still holding money that no settled file cleared |
| 1200 Inward Receivable | inward payments credited that no settled file cleared |
| 1900 Suspense | settled file lines that could not be cleanly matched |
| 1000 RBI | opening deposits, minus what really moved at RBI per the network's files |
| 5100 / 4100 | only what adjustments wrote off |

Every account also adds whatever adjustments moved into or out of it.

### 7. Every run starts from an empty stack (you chose this on Dec 5, 2026)

`hawk chaos` stops the stack and deletes the `pgdata` and `kafkadata` volumes, then starts it again. That is all local test data. It leaves `ivycache` (Spark's downloaded jars) alone.

**Why:** reproducible, comparable numbers. Phase 5's measurement also needs a switch with no settlement cycles yet.

**Cost:** about 2 extra minutes per run. `--keep-data` exists for debugging, and the report then says the run was not wiped.

### 8. The scenarios

| Scenario | What it proves | Built in |
|---|---|---|
| `judge_can_fail` | prove's own 38 tests: 26 hand-made corruptions, plus 5 on a real database whose guards are switched off | 6 |
| `same_payment_100_times` | 100 requests with one key, fired at the same instant: exactly one payment | 2 (idempotency) |
| `opposite_transfers` | X to Y and Y to X from 16 threads: no deadlock, no money created | 2 (lock order) |
| `switch_timeout_after_money` | the network moves the money and the reply is lost: recovery finishes it | 3 |
| `kill_ledger_mid_payment` | hard kill during a chaotic network: every key makes one payment, all agree with the network | 3 |
| `kill_debezium_and_kafka` | money keeps moving with the event pipeline dead; every event arrives later | 4 |
| `consumer_dupes_and_reorder` | the verifier gets 10% repeats, swapped neighbours and one lost event: it stores each event once, heals every swap, flags every backwards payment, and reports only the real gap | 4 |
| `settlement_faults` | 8 kinds of bad settlement data: each found, none invented, across every earlier scenario's payments | 5 |
| `settlement_file_attacks` | file repeated, one byte changed, cut short, forged, or arriving late; then a write-off, twice | 5 |

Not built yet, listed in every report as NOT BUILT:
- Kill Spark mid-batch (Phase 7).
- A poison event (Phase 7, DLQ).
- A new schema field (Phase 8).
- H12, gold totals (Phase 8).

## Study notes

**Invariant versus test.** A test checks one example ("this payment posts once"). An invariant is a rule about *all* data at *all* times ("no RRN ever posts twice"). prove checks invariants over the whole database, so it also covers cases nobody wrote a test for.

**Chaos engineering.** Break things on purpose, in a controlled way, and measure whether the system's promises still hold. The point is not "nothing crashed". The point is that **the money is still right afterwards**, which is why prove runs after every scenario.

**Why the judge must be able to fail.** Consider a checker with a bug that makes it always print PASS. It looks exactly like a correct bank. The only way to tell them apart is to feed it a broken bank and watch it fail. This is the idea behind *mutation testing*. `test_every_check_is_covered_by_a_corruption` makes sure no check is left untested.

**Guards and judge, two layers.**
- The database triggers (H2, H7, H8) stop a bad write at the moment it happens.
- prove catches anything that got past them anyway: a superuser, a bad restore, a buggy trigger.

The real-database test shows both layers. Each corruption is first refused by a guard. Then the guards are switched off (`session_replication_role = replica`, a superuser-only setting), the change goes through, and prove catches it.

**Snapshot isolation (REPEATABLE READ).** Without it, prove could read `payments` before a payment commits and `ledger_entries` after. It would then see entries with no payment and report a false failure.

**At-least-once delivery and idempotent consumers.**
- Kafka may deliver an event twice, for example after a consumer crash before its commit.
- A correct consumer stores by `event_id`, so a repeat changes nothing.
- It orders by `account_seq` or `version`, so a late event is held, or flagged, instead of being applied out of order.

## Honest limits

- prove judges what it can see. It cannot prove the code is bug-free, and a bug that writes consistent but wrong data in every table would pass. Example: both legs of an on-us payment use the wrong, but equal, amount.
- Opening deposits have no independent source. P17 takes the deposit journals as given.
- P16 and P17 judge settlement with today's verdicts. If an RRN's verdict changes *after* its cycle was settled, P17 reports a difference. An example is a duplicate of an already cleared line arriving in a later cycle. That is a real signal for a person to look at, not a bug in prove.
- `outbox_since` comes from Flyway's history table, which has no time zone. It works because the ledger and prove run on the same laptop.
- The chaos scenarios are a fixed list run in a fixed order with fixed seeds. They do not search for new failure combinations.
- The internal endpoints still have no authentication (see 0007).
