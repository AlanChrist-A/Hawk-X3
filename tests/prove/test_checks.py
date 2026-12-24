"""test_checks.py - a checker that cannot fail proves nothing: break the bank on purpose, one way at a time.

What it proves:
  1. The hand-built tiny bank (prove_bank.py) passes EVERY check. So the checks are not
     simply always failing.
  2. Each of 46 deliberate corruptions makes the check that guards that rule FAIL, with a
     plain-words example. Each corruption is one small change, like a bug or a tamperer would make.
  3. A source that was not read shows SKIP, never PASS.
  4. A check that crashes counts as FAIL.
Run: uv run pytest tests/prove/test_checks.py -q   (no Docker needed; about one second)
The other half: test_prove_database.py corrupts a REAL Postgres database and runs the real loader.
"""

from __future__ import annotations

from dataclasses import replace  # Copies a frozen record with one field changed.

import pytest
from prove_bank import A, B, tiny_bank  # The correct starting bank.

from hawk.prove import checks
from hawk.prove.snapshot import (Break, BronzeRow, DlqRow, Entry, GoldMovement, Journal, KafkaEvent, OutboxEvent,
                                 Payment, SilverPaymentEvent, Transition)


# Runs all checks and returns a small table: check -> PASS, FAIL or SKIP.
def status(s) -> dict[str, str]:
    """Check id -> PASS / FAIL / SKIP."""
    return {r.id: r.status for r in checks.run_all(s)}


# First the healthy bank: everything must pass. Otherwise the damage tests below prove nothing.
def test_the_correct_bank_passes_every_check():
    results = checks.run_all(tiny_bank())
    failing = {r.id: r.examples for r in results if r.status != "PASS"}
    assert failing == {}  # Nothing fails and nothing is skipped.
    p17 = next(r for r in results if r.id == "P17").measured  # The numbers worked out on paper.
    assert p17["1000"]["balance"] == 13_400 and p17["5100"]["balance"] == 300 and p17["2200"]["balance"] == 0


# ---- Small tools for the corruptions ------------------------------------------------------------
def entry(s, journal_kind: str, side: str):
    """The (index, entry) of the given side of the first journal of a kind."""
    jid = next(j.id for j in s.journals.values() if j.kind == journal_kind)
    return next((i, e) for i, e in enumerate(s.entries) if e.journal_id == jid and e.side == side)


# Helper: change one ledger line.
def set_entry(s, journal_kind: str, side: str, **changes) -> None:
    i, e = entry(s, journal_kind, side)
    s.entries[i] = replace(e, **changes)


# Helper: remove a whole journal, and its events too.
def drop_journal(s, kind: str) -> None:
    jid = next(j.id for j in s.journals.values() if j.kind == kind)
    del s.journals[jid]
    s.entries = [e for e in s.entries if e.journal_id != jid]
    s.outbox = [o for o in s.outbox if o.entry_id is None or any(e.id == o.entry_id for e in s.entries)]
    s.kafka = [k for k in s.kafka if any(o.id == k.event_id for o in s.outbox)]


# Helper: add a made-up ledger line together with its event.
def add_entry(s, journal_id: str, account: str, side: str, amount: int) -> None:
    """A line added later by a tamperer (with its event, so only the target check notices)."""
    e = Entry("e-extra", journal_id, account, side, amount, None, None, s.entries[-1].posted_at)
    s.entries.append(e)
    s.outbox.append(OutboxEvent("ev-extra", "entries", e.id, None, account, None))
    s.kafka.append(KafkaEvent("ev-extra", "hawk.ledger.entries.v1", "x"))


# Each corruption: (name, function that breaks the bank, the check that must FAIL).
def c_unbalanced(s):  # One line's amount changed: debits no longer equal credits.
    # Credit one paisa less than the debit.
    set_entry(s, "ON_US", "C", amount_paise=999)


def c_zero_amount(s):  # A zero-paise line (H3).
    # A payment of nothing.
    pid = "p-onus"
    s.payments[pid] = replace(s.payments[pid], amount_paise=0)


def c_stored_balance(s):  # Someone edits the stored balance directly.
    # Give an account one paisa that nobody paid.
    bal, seq = s.balances[A]
    s.balances[A] = (bal + 1, seq)


def c_history_edited(s):  # Someone edits an old line's balance_after.
    # Write a wrong "balance after" on one line.
    i, e = entry(s, "ON_US", "D")
    s.entries[i] = replace(e, balance_after=e.balance_after + 50)


def c_went_negative(s):  # A's deposit was really only 1,000: the later payments overdrew A.
    # A smaller opening deposit: later the account goes below zero.
    for side in ("D", "C"):
        set_entry(s, "OPENING_DEPOSIT", side, amount_paise=1_000)


def c_missing_account(s):  # An account vanished from the chart, so its money is unaccounted for.
    # A bank account is missing.
    del s.accounts["00000000-0000-0000-0000-000000005100"]


def c_two_keys_one_payment(s):  # Two idempotency keys claim the same payment.
    # Two keys point to the same payment.
    s.idempotency.append(("another-key", "p-onus"))


def c_rrn_twice(s):  # A second payment reuses RRN R1 (H5).
    # The same RRN is used twice.
    s.payments["p-copy"] = replace(s.payments["p-r1"], id="p-copy")


def c_illegal_move(s):  # A REVERSED payment "comes back" as POSTED.
    # A move the state machine forbids: REVERSED -> POSTED.
    s.transitions.append(Transition("p-r2", "REVERSED", "POSTED", s.transitions[-1].at, "t-bad"))
    s.payments["p-r2"] = replace(s.payments["p-r2"], state="POSTED")


def c_state_without_history(s):  # The payment row says FAILED, its history says POSTED.
    # The payment says FAILED, but its money has moved.
    s.payments["p-onus"] = replace(s.payments["p-onus"], state="FAILED")


def c_money_to_wrong_customer(s):  # The on-us credit went to the sender instead of the receiver.
    # The money goes to the wrong account.
    set_entry(s, "ON_US", "C", account_id=A)


def c_reversal_missing(s):  # A declined outward payment was never given back.
    # The payment is reversed, but the money never came back.
    drop_journal(s, "OUTWARD_REVERSAL")


def c_unknown_journal(s):  # A journal with no payment and no known purpose: money from nowhere.
    # A journal of an unknown kind.
    s.journals["j-gift"] = Journal("j-gift", None, "GIFT")
    add_entry(s, "j-gift", "00000000-0000-0000-0000-000000001000", "D", 50)
    add_entry(s, "j-gift", "00000000-0000-0000-0000-000000001900", "C", 50)


def c_sequence_gap(s):  # One of B's lines skipped a number.
    # A hole in the numbering of one account.
    i, e = max(((i, e) for i, e in enumerate(s.entries) if e.account_id == B), key=lambda x: x[1].account_seq)
    s.entries[i] = replace(e, account_seq=e.account_seq + 1)


def c_outbox_event_missing(s):  # A ledger line was written but its event was not (H9).
    # One ledger line has no event.
    s.outbox = [o for o in s.outbox if o.topic != "entries" or o.entry_id != s.entries[3].id]


def c_outbox_event_invented(s):  # An event that describes no real line.
    # An event for a line that does not exist.
    s.outbox.append(OutboxEvent("ev-fake", "entries", "e-nope", None, A, 99))


def c_kafka_lost(s):  # Kafka never got one committed event.
    # One event never reached Kafka.
    s.kafka = s.kafka[1:]


def c_kafka_invented(s):  # Kafka has an event no outbox row made.
    # An event in Kafka that we never sent.
    s.kafka.append(KafkaEvent("ev-from-nowhere", "hawk.ledger.payments.v1", "payment.state.changed"))


def c_still_pending(s):  # A payment is still in flight.
    # A payment that stays unfinished.
    s.payments["p-r1"] = replace(s.payments["p-r1"], state="PENDING")


def c_network_disagrees(s):  # The network moved R2's money, Hawk reversed it, and nobody noticed.
    # The network says success, we say reversed.
    s.switch = [replace(t, status="SUCCESS") if t.rrn == "R2" else t for t in s.switch]


def c_posting_wrong_totals(s):  # The settlement record claims more matched money than the file supports.
    # The settlement was posted with a wrong amount.
    s.postings = [replace(p, matched_outward=p.matched_outward + 1) for p in s.postings]


def c_settlement_journal_shifted(s):  # One paisa more cleared from 2200 and taken from RBI: still balanced!
    set_entry(s, "SETTLEMENT", "D", amount_paise=2_001)  # The 2200 debit line...
    i, e = next((i, e) for i, e in enumerate(s.entries) if e.account_id.endswith("1000") and e.side == "C"
                and s.journals[e.journal_id].kind == "SETTLEMENT")
    s.entries[i] = replace(e, amount_paise=1_601)  # ...and the RBI credit line, so P01 still passes.


def c_file_imported_not_settled(s):  # Cycle 2 arrived but nobody posted its settlement.
    from hawk.prove.snapshot import SettlementFile
    # A settlement file that nobody posted.
    s.files.append(SettlementFile("sha2", 2, s.files[0].cutoff))


def c_break_missing(s):  # The unexplained R9 line is in suspense, but no break records it.
    # A disagreement that nobody wrote down.
    s.breaks = {}


def c_breaks_auto_cleared_wrongly(s):  # The break was closed as "fixed itself" although nothing fixed it.
    # Closed by itself, although it was written off with a booking.
    s.breaks = {"R9": Break("R9", "UNKNOWN_SETTLEMENT", "AUTO_CLEARED")}


def c_network_amount_differs(s):  # The network says R1 moved 2,001; Hawk and the file say 2,000.
    # The network and we disagree about the amount.
    s.switch = [replace(t, amount_paise=2_001) if t.rrn == "R1" else t for t in s.switch]


# ---- Phase 7: bronze and the DLQ ---------------------------------------------------------------
def poison_index(s) -> int:
    return next(i for i, m in enumerate(s.messages) if m.reject_reason)


def c_bronze_lost_a_message(s):  # A micro-batch was lost (e.g. checkpoint moved on without the Iceberg commit).
    # From here on, the lake is damaged. First: one row is missing.
    del s.bronze[2]


def c_bronze_wrote_a_batch_twice(s):  # A replayed batch was written again (no replay guard).
    # One row twice.
    s.bronze.append(s.bronze[2])


def c_bronze_changed_a_message(s):  # Bronze must be a byte-for-byte copy.
    # The content of one row was changed.
    s.bronze[1] = replace(s.bronze[1], value_fp="value-edited")


def c_bronze_invented_a_message(s):  # Bronze holds an offset Kafka still keeps but never had.
    # A row that Kafka never had.
    b = s.bronze[0]
    s.messages = [m for m in s.messages if (m.topic, m.offset) != (b.topic, b.offset)]


def c_bronze_file_damaged(s):  # lakeread found a Parquet file shorter than its manifest says.
    # A data file with fewer rows than promised.
    s.lake_problems.append("bronze.events: data/x.parquet holds 9 rows, its manifest says 10")


def c_poison_not_in_dlq(s):  # The poison message got into bronze but was never quarantined.
    # The quarantine is empty, although there was a broken event.
    s.dlq = []


def c_good_event_in_dlq(s):  # A good event was wrongly quarantined: silver would skip real money.
    # A good event was put into quarantine.
    m = s.messages[0]
    s.dlq.append(DlqRow(m.topic, m.partition, m.offset, m.value_fp, "BAD:amount_paise"))


def c_bronze_calls_poison_good(s):  # Bronze's validator let the poison through as a good event.
    # A broken event was marked as good.
    i = poison_index(s)
    s.bronze[i] = replace(s.bronze[i], valid=True, reject_reason=None)


def c_dlq_wrong_reason(s):  # The DLQ row gives a different reason than the judge finds.
    # The wrong reason in the quarantine.
    s.dlq[0] = replace(s.dlq[0], reject_reason="WRONG_TYPE")


# ---- Phase 8: silver and gold ---------------------------------------------------------------------
def c_silver_lost_an_entry(s):  # A MERGE dropped a row (e.g. the batch committed without it).
    # Silver (cleaned data): a line is missing.
    del s.silver_entries[3]


def c_silver_entry_twice(s):  # A replayed batch was INSERTED again instead of MERGEd (no dedupe by event_id).
    # A line twice.
    s.silver_entries.append(s.silver_entries[3])


def c_silver_wrong_amount(s):  # Parsing turned 1,000 paise into 1,000 rupees, or similar.
    # Paise taken for rupees: 100 times too much.
    s.silver_entries[4] = replace(s.silver_entries[4], amount_paise=s.silver_entries[4].amount_paise * 100)


def c_silver_lost_the_new_column(s):  # Schema evolution failed: currency was dropped on new events.
    # The currency is lost.
    i = next(i for i, r in enumerate(s.silver_entries) if r.currency == "INR")
    s.silver_entries[i] = replace(s.silver_entries[i], currency=None)


def c_silver_payment_stale_state(s):  # Out-of-order events: an older version overwrote the current state.
    # An old state instead of the last one.
    i = next(i for i, p in enumerate(s.silver_payments) if p.payment_id == "p-r2")
    s.silver_payments[i] = replace(s.silver_payments[i], state="PENDING", version=0)


def c_silver_invented_payment_event(s):  # Silver holds an event the ledger never published.
    # An event that never happened.
    s.silver_payment_events.append(SilverPaymentEvent("ev-ghost", "p-onus", "REFUNDED", 1, "INR"))


def c_gold_lost_a_day(s):  # A late event's day was never rebuilt.
    # Gold (daily totals): a whole day is missing.
    first = min(g.business_date for g in s.gold_movement)
    s.gold_movement = [g for g in s.gold_movement if g.business_date != first]


def c_gold_wrong_debit(s):  # One gold row is off by one paisa.
    # One paisa too much in a total.
    s.gold_movement[2] = replace(s.gold_movement[2], debit_paise=s.gold_movement[2].debit_paise + 1)


def c_gold_double_row(s):  # A rebuild APPENDED instead of overwriting the day.
    # A total twice.
    s.gold_movement.append(s.gold_movement[0])


def c_gold_on_utc_day(s):  # Gold used the UTC calendar instead of India's: rows land on the wrong day.
    # Everything booked on the first day.
    s.gold_movement = [replace(g, business_date=min(x.business_date for x in s.gold_movement)) for g in s.gold_movement]
    merged = {}
    for g in s.gold_movement:  # Re-add per (day, account) so the totals still add up: only the DAY is wrong.
        k = (g.business_date, g.account_id)
        m = merged.get(k)
        merged[k] = g if m is None else GoldMovement(k[0], k[1], m.debit_paise + g.debit_paise,
                                                     m.credit_paise + g.credit_paise, m.entries + g.entries)
    s.gold_movement = list(merged.values())


def c_gold_payment_in_old_state(s):  # The payments day was not rebuilt after a state change.
    # A payment counted under the wrong state.
    i = next(i for i, g in enumerate(s.gold_payments) if g.state == "REVERSED")
    s.gold_payments[i] = replace(s.gold_payments[i], state="PENDING")


# The list: how to damage the bank, and which check must notice it. CHANGE ME: a new check needs a new line here.
CORRUPTIONS = [
    (c_unbalanced, "P01"), (c_zero_amount, "P02"), (c_stored_balance, "P03"), (c_history_edited, "P03"),
    (c_went_negative, "P04"), (c_missing_account, "P05"), (c_two_keys_one_payment, "P06"), (c_rrn_twice, "P07"),
    (c_illegal_move, "P08"), (c_state_without_history, "P08"), (c_money_to_wrong_customer, "P09"),
    (c_reversal_missing, "P09"), (c_unknown_journal, "P10"), (c_sequence_gap, "P11"),
    (c_outbox_event_missing, "P12"), (c_outbox_event_invented, "P12"), (c_kafka_lost, "P13"),
    (c_kafka_invented, "P13"), (c_still_pending, "P14"), (c_network_disagrees, "P15"),
    (c_posting_wrong_totals, "P16"), (c_settlement_journal_shifted, "P17"), (c_file_imported_not_settled, "P16"),
    (c_break_missing, "P18"), (c_breaks_auto_cleared_wrongly, "P18"), (c_network_amount_differs, "P15"),
    (c_bronze_lost_a_message, "P19"), (c_bronze_wrote_a_batch_twice, "P19"), (c_bronze_changed_a_message, "P19"),
    (c_bronze_invented_a_message, "P19"), (c_bronze_file_damaged, "P19"), (c_poison_not_in_dlq, "P20"),
    (c_good_event_in_dlq, "P20"), (c_bronze_calls_poison_good, "P20"), (c_dlq_wrong_reason, "P20"),
    (c_silver_lost_an_entry, "P21"), (c_silver_entry_twice, "P21"), (c_silver_wrong_amount, "P21"),
    (c_silver_lost_the_new_column, "P21"), (c_silver_payment_stale_state, "P21"),
    (c_silver_invented_payment_event, "P21"), (c_gold_lost_a_day, "P22"), (c_gold_wrong_debit, "P22"),
    (c_gold_double_row, "P22"), (c_gold_on_utc_day, "P22"), (c_gold_payment_in_old_state, "P22"),
]


@pytest.mark.parametrize("corrupt, must_fail", CORRUPTIONS, ids=[c.__name__[2:] for c, _ in CORRUPTIONS])
# Damage one thing, run all checks, and the right one must fail.
def test_each_corruption_is_caught(corrupt, must_fail):
    s = tiny_bank()
    corrupt(s)
    results = {r.id: r for r in checks.run_all(s)}
    assert results[must_fail].status == "FAIL", f"{must_fail} did not notice {corrupt.__name__}"
    assert results[must_fail].examples  # It says what is wrong, in words.


# No check without a test that shows it can fail.
def test_every_check_is_covered_by_a_corruption():
    """No check may go untested: each one must have failed at least once above."""
    covered = {cid for _, cid in CORRUPTIONS}
    assert covered == {f"P{i:02d}" for i in range(1, len(checks.CHECKS) + 1)}


# Repeated events are normal in Kafka, and our own test events are known. Neither is an error.
def test_forged_and_duplicate_kafka_events_are_allowed():
    """At-least-once delivery repeats events, and Phase 4's forged test events are known fixtures."""
    s = tiny_bank()
    s.kafka += s.kafka[:3]  # Three events delivered twice.
    s.kafka.append(KafkaEvent("forged-1", "hawk.ledger.entries.v1", "test.forged"))
    r = next(r for r in checks.run_all(s) if r.id == "P13")
    assert r.status == "PASS" and r.measured["duplicate_deliveries"] == 3 and r.measured["known_forged_test_events"] == 1


# A disagreement that is written down and open is being worked on, so it is no failure.
def test_an_open_break_explains_a_disagreement():
    """The same disagreement as c_network_disagrees, but recon recorded it: that is the system working."""
    s = tiny_bank()
    c_network_disagrees(s)
    s.breaks["R2"] = Break("R2", "STATUS_MISMATCH", "OPEN")
    assert status(s)["P15"] == "PASS"


# What was not read cannot be judged. SKIP is honest, PASS would be a lie.
def test_unread_sources_are_skipped_never_passed():
    s = tiny_bank()
    s.switch, s.kafka = None, None
    st = status(s)
    assert {k: st[k] for k in ("P13", "P15", "P16", "P17", "P18")} == dict.fromkeys(("P13", "P15", "P16", "P17", "P18"), "SKIP")


# The lake and Kafka are read a moment apart. Small differences at both ends are normal.
def test_bronze_may_be_ahead_of_the_kafka_read_or_hold_what_kafka_already_deleted():
    """Bronze rows newer than the Kafka read, or older than Kafka still keeps, are not judged."""
    s = tiny_bank()
    topic = "hawk.ledger.payments.v1"
    low, end = s.kafka_marks[(topic, 0)]
    s.bronze.append(BronzeRow(topic, 0, end + 3, "k", "v", True, None))  # Arrived after the Kafka read.
    s.kafka_marks[(topic, 0)] = (2, end)  # Kafka's retention deleted offsets 0 and 1...
    s.messages = [m for m in s.messages if not (m.topic == topic and m.offset < 2)]  # ...so the read starts at 2.
    r = next(r for r in checks.run_all(s) if r.id == "P19")
    assert r.status == "PASS" and r.measured["bronze_newer_than_picture"] == 1
    assert r.measured["bronze_older_than_kafka_keeps"] == 2


# Without the lake or without Kafka there is nothing to compare.
def test_bronze_checks_are_skipped_when_bronze_or_kafka_was_not_read():
    s = tiny_bank()
    s.bronze = None
    assert {status(s)[c] for c in ("P19", "P20")} == {"SKIP"}
    s = tiny_bank()
    s.messages = None
    assert {status(s)[c] for c in ("P19", "P20")} == {"SKIP"}


# Checks the made-up bank itself: it must contain the difficult cases.
def test_the_tiny_bank_crosses_india_midnight_and_has_old_and_new_events():
    """The Phase 8 test bank must really exercise business dates and schema evolution, or P21/P22 prove little."""
    s = tiny_bank()
    assert len({g.business_date for g in s.gold_movement}) == 2  # Two India days...
    assert len({e.posted_at.date() for e in s.entries}) == 1  # ...in one UTC day.
    assert {r.currency for r in s.silver_entries} == {None, "INR"}  # Rows from before and after "V8".


# Each layer is judged on its own, so a failure points at the right place.
def test_silver_and_gold_damage_does_not_leak_into_the_other_check():
    """Each Phase 8 check guards its own layer: wrong silver alone fails P21 only; wrong gold alone, P22 only."""
    s = tiny_bank()
    c_silver_wrong_amount(s)
    assert (status(s)["P21"], status(s)["P22"]) == ("FAIL", "PASS")
    s = tiny_bank()
    c_gold_wrong_debit(s)
    assert (status(s)["P21"], status(s)["P22"]) == ("PASS", "FAIL")


# The lake was not read: SKIP, not PASS.
def test_silver_and_gold_checks_are_skipped_when_the_lake_was_not_read():
    s = tiny_bank()
    s.silver_entries = None
    assert {status(s)[c] for c in ("P21", "P22")} == {"SKIP"}


# If a check itself crashes, it counts as a failure. Never swallow it.
def test_a_crashing_check_counts_as_a_failure():
    s = tiny_bank()
    s.payments["p-broken"] = Payment("p-broken", "ON_US", "POSTED", 5, A, B, None, None)  # No history, no journal...
    s.transitions.append(Transition("p-broken", None, "POSTED", s.transitions[-1].at, "t-x"))
    s.entries.append(Entry("e-orphan", "j-missing", "not-an-account", "D", 5, None, None, s.entries[-1].posted_at))
    results = checks.run_all(s)  # An entry on an unknown account makes some checks crash; none may PASS silently.
    assert any(r.status == "FAIL" for r in results)
    assert all(r.status in ("PASS", "FAIL") for r in results)
