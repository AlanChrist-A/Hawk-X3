"""checks.py - every check `hawk prove` makes, as pure functions over a Snapshot.

What this file does: run_all(snapshot) returns one Result per check (PASS, FAIL or SKIP), each
  with a count of bad items and a few examples in plain words.
Why pure functions: no database, no network. A test can build a tiny bank by hand, break ONE
  thing, and confirm the matching check fails (tests/prove/test_checks.py). A checker that cannot
  fail proves nothing.
Why it is written separately from the ledger: prove re-derives every number its own way, from
  the raw rows. It never calls the ledger's Java code or the recon engine's classify(). If it
  reused their logic, a bug there would also hide here.

The checks (ARCHITECTURE.md section 10; H numbers are the invariants in section 2):
  P01 H1   every journal's debits equal its credits
  P02 H3   every amount is whole paise above zero
  P03 H7   every stored balance (and every balance_after) equals the sum of its entries
  P04 H6   no customer or merchant balance ever went below zero, at any point in history
  P05 --   the books balance: debit-side accounts total = credit-side accounts total
  P06 H4   one idempotency key made at most one payment
  P07 H5   one RRN posted at most once
  P08 H8   every payment's history is a legal path ending in its current state
  P09 H8   every payment has exactly the journals its state needs, on the right accounts, for its amount
  P10 --   every journal without a payment is a valid deposit, settlement or adjustment
  P11 H10  every customer/merchant account's sequence is 1, 2, 3 ... with no gap
  P12 H9   every ledger change has its outbox event, and no event exists without its change
  P13 H9   every outbox event reached Kafka, and Kafka holds no invented event (poison is P20's job)
  P14 --   nothing is in flight (no PENDING payment, nothing DELIVERING), so the picture is final
  P15 --   the ledger and the network agree on every RRN, or an open break explains why not
  P16 --   every settlement journal matches its file and the matched money prove recomputes
  P17 H11  every system account's balance is explained to the paisa
  P18 H11  every unexplained settlement line or unsettled payment has a break
  P19 H9   every Kafka message is in Iceberg bronze exactly once, byte for byte (Phase 7)
  P20 --   every poison message is in the DLQ with the judge's reason, and no good event is (Phase 7)
  P21 H9   silver holds every ledger entry, payment event and payment exactly once, field for field (Phase 8)
  P22 H12  gold totals equal ledger totals: per day and account, per day and journal kind, per day,
           type and state of payment, and every account's balance (Phase 8)
Safe to change: add a check = add a function and list it in CHECKS. Keep every check pure.
"""

from __future__ import annotations  # Modern type hints.

from collections import Counter, defaultdict  # Counting and grouping.
from dataclasses import dataclass, field  # The Result record.
from datetime import date, datetime, timedelta, timezone  # Phase 8: India business dates.

from hawk.prove.snapshot import (CLEARING, RBI, RECEIVABLE, SUSPENSE, Entry, Payment, Snapshot,
                                 system_id)

EXAMPLES = 5  # CHANGE ME: how many example problems each check prints.
MONEY_MOVED_OUT = {"PENDING", "POSTED", "REFUNDED"}  # Outward states whose debit still sits in 2200 (PENDING = held).
FORGED = "test.forged"  # Phase 4's forged gap events. Since Phase 7 contract.py calls them poison (WRONG_TYPE).
# Legal state moves (ARCHITECTURE.md 5.4). None = "the payment was created in this state".
ALLOWED_MOVES = {(None, "PENDING"), (None, "POSTED"), (None, "FAILED"),
                 ("PENDING", "POSTED"), ("PENDING", "REVERSED"), ("POSTED", "REFUNDED")}
# Which journals each (type, state) must have, no more and no fewer.
EXPECTED_JOURNALS = {
    ("ON_US", "POSTED"): {"ON_US"},
    ("ON_US", "FAILED"): set(),  # Refused (e.g. not enough money): nothing posted.
    ("ON_US", "REFUNDED"): {"ON_US", "ON_US_REFUND"},
    ("OUTWARD", "FAILED"): set(),  # Refused before any money moved.
    ("OUTWARD", "PENDING"): {"OUTWARD_DEBIT"},  # Money held in 2200 while the network decides.
    ("OUTWARD", "POSTED"): {"OUTWARD_DEBIT"},
    ("OUTWARD", "REVERSED"): {"OUTWARD_DEBIT", "OUTWARD_REVERSAL"},  # Debited, then given back.
    ("OUTWARD", "REFUNDED"): {"OUTWARD_DEBIT"},  # The refund is its own INWARD payment.
    ("INWARD", "POSTED"): {"INWARD_CREDIT"},  # Or OUTWARD_REFUND for a refund (handled below).
    ("INWARD", "FAILED"): set(),  # Hawk rejected it: nothing posted.
}
# For each payment journal: (account debited, account credited), given the payment.
JOURNAL_SIDES = {
    "ON_US": lambda p: (p.from_account, p.to_account),
    "ON_US_REFUND": lambda p: (p.to_account, p.from_account),
    "OUTWARD_DEBIT": lambda p: (p.from_account, CLEARING),
    "OUTWARD_REVERSAL": lambda p: (CLEARING, p.from_account),
    "INWARD_CREDIT": lambda p: (RECEIVABLE, p.to_account),
    "OUTWARD_REFUND": lambda p: (RECEIVABLE, p.to_account),  # to_account = the original sender, getting money back.
}
FORWARD_KINDS = {"OUTWARD_DEBIT", "INWARD_CREDIT", "OUTWARD_REFUND"}  # Journals that move an RRN's money the first time.
# Phase 8: the bank's calendar for gold. India Standard Time has no daylight saving, so a fixed +05:30 is
# exact. CHANGE ME together with HAWK_BUSINESS_TZ in src/hawk/lake/silver_gold.py (they must agree).
IST = timezone(timedelta(hours=5, minutes=30))


# The day in India, because that is where the bank is.
def business_date(at: datetime) -> date:
    """The India calendar day of an instant: which gold row it belongs to."""
    return at.astimezone(IST).date()


@dataclass
# The result of one check.
class Result:
    id: str  # P01 ... P18.
    invariant: str  # H1 ... H12, or "--" for a supporting check.
    title: str  # Plain-words name.
    status: str  # PASS, FAIL or SKIP (a source was not loaded).
    bad: int  # How many things are wrong.
    examples: list[str] = field(default_factory=list)  # The first few, in plain words.
    measured: dict = field(default_factory=dict)  # Useful numbers for the report (counts, totals).


# No problems = PASS. At most a few examples are kept.
def _result(cid: str, inv: str, title: str, problems: list[str], measured: dict | None = None) -> Result:
    """PASS when there are no problems, otherwise FAIL with the first few as examples."""
    return Result(cid, inv, title, "FAIL" if problems else "PASS", len(problems), problems[:EXAMPLES], measured or {})


# SKIP = could not be checked. Never pretend that is a PASS.
def _skip(cid: str, inv: str, title: str, why: str) -> Result:
    return Result(cid, inv, title, "SKIP", 0, [why])


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def signed(e: Entry, normal_side: str) -> int:
    """How much this entry moves an account's balance: + on its normal side, - on the other."""
    return e.amount_paise if e.side == normal_side else -e.amount_paise


# Groups the ledger entries, for example by account.
def entries_by(s: Snapshot, attr: str) -> dict[str, list[Entry]]:
    """Groups entries by journal_id or account_id."""
    out: dict[str, list[Entry]] = defaultdict(list)
    for e in s.entries:
        out[getattr(e, attr)].append(e)
    return out


# Adds up a balance from its entries. The stored balance is not trusted.
def account_balance(s: Snapshot, account_id: str) -> int:
    """An account's balance computed from its entries alone, signed by its normal side."""
    normal = s.accounts[account_id].normal_side
    return sum(signed(e, normal) for e in s.entries if e.account_id == account_id)


# Did money really leave or arrive with this payment?
def money_moved(p: Payment) -> bool:
    """True when the network really moved this payment's money (and the ledger agrees it did)."""
    if p.type == "OUTWARD":
        return p.state in ("POSTED", "REFUNDED")  # REFUNDED = posted, later returned by a new INWARD payment.
    return p.type == "INWARD" and p.state == "POSTED"


# Decides BY ITSELF which file lines match. It does not trust the reconciliation program.
def clean_matched(s: Snapshot) -> set[str]:
    """
    RRNs whose settlement line is "cleanly matched", worked out from scratch (not with recon's code):
      exactly one line in all files, exactly one ledger payment that moved money, a SUCCESS in the
      network log, and the same direction and amount in all three places.
    Only these lines may clear 2200 / 1200. Everything else in a file belongs in 1900 Suspense.
    """
    if s.switch is None:
        return set()
    # Lines per RRN, payments per RRN, network rows per RRN.
    line_count = Counter(ln.rrn for ln in s.lines)
    pays: dict[str, list[Payment]] = defaultdict(list)
    for p in s.payments.values():
        if p.rrn:
            pays[p.rrn].append(p)
    net = {t.rrn: t for t in s.switch}
    out = set()
    # A line is clean only when there is exactly one of each and all agree.
    for ln in s.lines:
        if line_count[ln.rrn] != 1 or len(pays.get(ln.rrn, [])) != 1:
            continue  # Repeated somewhere, or Hawk has no (or two) payments: not clean.
        p, t = pays[ln.rrn][0], net.get(ln.rrn)
        if not money_moved(p) or t is None or t.status != "SUCCESS":
            continue
        if t.direction != p.type or t.amount_paise != p.amount_paise:
            continue  # Network and ledger disagree.
        if ln.direction != p.type or ln.amount_paise != p.amount_paise:
            continue  # File and ledger disagree.
        out.add(ln.rrn)
    return out


# Payments whose settlement is finished.
def cleared_rrns(s: Snapshot) -> set[str]:
    """Clean RRNs whose file has been settled (posted): their money has left 2200 / 1200."""
    posted = {p.cycle for p in s.postings}
    clean = clean_matched(s)
    return {ln.rrn for ln in s.lines if ln.cycle in posted and ln.rrn in clean}


# Is there a break that explains this difference?
def explained(s: Snapshot, rrn: str) -> bool:
    """A difference is explained when a break records it and is not AUTO_CLEARED (OPEN, ADJUSTED, WRITTEN_OFF)."""
    b = s.breaks.get(rrn)
    return b is not None and b.state != "AUTO_CLEARED"


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------
def p01_journals_balanced(s: Snapshot) -> Result:
    problems = []
    by_journal = entries_by(s, "journal_id")
    # For each journal: add up both sides.
    for jid in s.journals:
        lines = by_journal.get(jid, [])
        debits = sum(e.amount_paise for e in lines if e.side == "D")
        credits = sum(e.amount_paise for e in lines if e.side == "C")
        if not lines:
            problems.append(f"journal {jid} has no entries")
        elif debits != credits:  # CAREFUL: the core double-entry rule.
            problems.append(f"journal {jid}: debits {debits} paise, credits {credits} paise")
    # And no entry may point at a journal that does not exist.
    for jid in by_journal:
        if jid not in s.journals:
            problems.append(f"entries point at journal {jid}, which does not exist")
    return _result("P01", "H1", "Every journal's debits equal its credits", problems,
                   {"journals": len(s.journals), "entries": len(s.entries)})


def p02_positive_amounts(s: Snapshot) -> Result:
    # Every amount must be above zero, everywhere.
    problems = [f"entry {e.id}: {e.amount_paise} paise" for e in s.entries if e.amount_paise <= 0]
    problems += [f"payment {p.id}: {p.amount_paise} paise" for p in s.payments.values() if p.amount_paise <= 0]
    problems += [f"file line {ln.rrn}: {ln.amount_paise} paise" for ln in s.lines if ln.amount_paise <= 0]
    problems += [f"adjustment {a.reference}: {a.amount_paise} paise" for a in s.adjustments if a.amount_paise <= 0]
    return _result("P02", "H3", "Every amount is whole paise above zero", problems)


# Goes through each customer's account, oldest entry first, and adds up again.
def _walk_accounts(s: Snapshot):
    """Yields (account, its entries in sequence order, running balances) for customer/merchant accounts."""
    by_account = entries_by(s, "account_id")
    for a in s.accounts.values():
        if a.kind == "SYSTEM":
            continue
        rows = sorted(by_account.get(a.id, []), key=lambda e: (e.account_seq or 0, e.posted_at))
        running, sums = 0, []
        for e in rows:
            running += signed(e, a.normal_side)
            sums.append(running)
        yield a, rows, sums


# Does every stored balance equal the sum of its entries?
def p03_balances_match_entries(s: Snapshot) -> Result:
    problems = []
    for a, rows, sums in _walk_accounts(s):
        for e, want in zip(rows, sums):
            if e.balance_after != want:  # The history itself was changed (or written wrongly).
                problems.append(f"account {a.id} seq {e.account_seq}: balance_after {e.balance_after}, entries say {want}")
                break  # One example per account is enough.
        # Also the final balance.
        stored = s.balances.get(a.id)
        final = sums[-1] if sums else 0
        if stored is None:
            problems.append(f"account {a.id} has no balance row")
        elif stored[0] != final:
            problems.append(f"account {a.id}: stored balance {stored[0]}, entries say {final}")
    for acct in s.balances:
        if acct in s.accounts and s.accounts[acct].kind == "SYSTEM":
            problems.append(f"system account {acct} has a balance row (system balances come from entries only)")
    return _result("P03", "H7", "Every stored balance equals the sum of its entries", problems,
                   {"accounts_checked": sum(1 for a in s.accounts.values() if a.kind != "SYSTEM")})


# No customer may ever have been below zero, not even for a moment.
def p04_never_negative(s: Snapshot) -> Result:
    problems = []
    for a, rows, sums in _walk_accounts(s):
        for e, bal in zip(rows, sums):
            if bal < 0:  # At this point in history the customer had less than nothing.
                problems.append(f"account {a.id} went to {bal} paise at seq {e.account_seq}")
                break
    return _result("P04", "H6", "No customer or merchant balance ever went below zero", problems)


# Assets on one side, debts on the other: both must be equal.
def p05_books_balance(s: Snapshot) -> Result:
    """Assets + expenses (debit-side accounts) must equal liabilities + income (credit-side accounts)."""
    debit_side = credit_side = 0
    by_account = entries_by(s, "account_id")
    for a in s.accounts.values():
        bal = sum(signed(e, a.normal_side) for e in by_account.get(a.id, []))
        if a.normal_side == "D":
            debit_side += bal
        else:
            credit_side += bal
    problems = [] if debit_side == credit_side else [f"debit-side accounts {debit_side} paise, credit-side {credit_side} paise"]
    return _result("P05", "--", "The books balance (assets + expenses = liabilities + income)", problems,
                   {"debit_side_paise": debit_side, "credit_side_paise": credit_side})


# One key, one payment.
def p06_one_payment_per_key(s: Snapshot) -> Result:
    problems = []
    uses = Counter(pid for _, pid in s.idempotency if pid is not None)
    problems += [f"payment {pid} is claimed by {n} idempotency keys" for pid, n in uses.items() if n > 1]
    problems += [f"key {k} points at payment {pid}, which does not exist"
                 for k, pid in s.idempotency if pid is not None and pid not in s.payments]
    return _result("P06", "H4", "One idempotency key made at most one payment", problems,
                   {"keys": len(s.idempotency), "keys_still_running": sum(1 for _, p in s.idempotency if p is None)})


# One RRN, one payment, booked once.
def p07_rrn_once(s: Snapshot) -> Result:
    problems = []
    rrn_payments = Counter(p.rrn for p in s.payments.values() if p.rrn)
    problems += [f"RRN {r} belongs to {n} payments" for r, n in rrn_payments.items() if n > 1]
    forward = Counter()  # RRN -> how many journals moved its money the first time.
    for j in s.journals.values():
        p = s.payments.get(j.payment_id) if j.payment_id else None
        if p and p.rrn and j.kind in FORWARD_KINDS:
            forward[p.rrn] += 1
    problems += [f"RRN {r} was posted {n} times" for r, n in forward.items() if n > 1]
    return _result("P07", "H5", "One network reference (RRN) posts at most once", problems,
                   {"network_payments": len(rrn_payments)})


# The history of each payment must be a path the state machine allows.
def p08_legal_history(s: Snapshot) -> Result:
    problems = []
    by_payment = defaultdict(list)
    for t in s.transitions:
        by_payment[t.payment_id].append(t)
    for pid in by_payment:
        if pid not in s.payments:
            problems.append(f"history rows for payment {pid}, which does not exist")
    for p in s.payments.values():
        todo = list(by_payment.get(p.id, []))
        if not todo:
            problems.append(f"payment {p.id} ({p.state}) has no history at all")
            continue
        # Follow the path step by step from the beginning.
        state, path = None, []
        while todo:  # Follow the chain: each move must start where the last one ended.
            nxt = [t for t in todo if t.from_state == state]
            if len(nxt) != 1:
                problems.append(f"payment {p.id}: history breaks after {path or ['created']} "
                                f"({len(nxt)} moves start from {state})")
                break
            t = nxt[0]
            if (t.from_state, t.to_state) not in ALLOWED_MOVES:
                problems.append(f"payment {p.id}: illegal move {t.from_state} -> {t.to_state}")
            state = t.to_state
            path.append(state)
            todo.remove(t)
        else:
            # The path must end in the state that the payment has now.
            if state != p.state:
                problems.append(f"payment {p.id}: history ends in {state}, but the payment says {p.state}")
    return _result("P08", "H8", "Every payment's history is a legal path to its current state", problems,
                   {"payments": len(s.payments), "history_rows": len(s.transitions)})


# Each payment has exactly the journals that belong to its state, between the right accounts.
def p09_journals_match_payments(s: Snapshot) -> Result:
    problems = []
    by_journal = entries_by(s, "journal_id")
    kinds = defaultdict(set)  # payment -> journal kinds it has.
    for j in s.journals.values():
        if j.payment_id is None:
            continue
        p = s.payments.get(j.payment_id)
        if p is None:
            problems.append(f"journal {j.id} ({j.kind}) belongs to payment {j.payment_id}, which does not exist")
            continue
        kinds[p.id].add(j.kind)
        # The recipe for this kind of journal.
        rule = JOURNAL_SIDES.get(j.kind)
        if rule is None:
            problems.append(f"journal {j.id}: unknown payment journal kind {j.kind}")
            continue
        want_debit, want_credit = rule(p)
        lines = by_journal.get(j.id, [])
        # What is booked, and what should be.
        got = sorted((e.side, e.account_id, e.amount_paise) for e in lines)
        want = sorted([("D", want_debit, p.amount_paise), ("C", want_credit, p.amount_paise)])
        if got != want:  # Wrong account, wrong amount, or extra lines: money went somewhere it should not.
            problems.append(f"journal {j.id} ({j.kind}) for payment {p.id}: lines {got}, expected {want}")
    for p in s.payments.values():
        # Which journals should this payment have?
        want = EXPECTED_JOURNALS.get((p.type, p.state))
        if want is None:
            problems.append(f"payment {p.id}: {p.type} cannot be in state {p.state}")
            continue
        if p.type == "INWARD" and p.state == "POSTED" and p.original_payment_id:
            want = {"OUTWARD_REFUND"}  # A refund of our own earlier outward payment.
        if kinds.get(p.id, set()) != want:
            problems.append(f"payment {p.id} {p.type} {p.state}: journals {sorted(kinds.get(p.id, set()))}, expected {sorted(want)}")
    return _result("P09", "H8", "Every payment has exactly the journals its state needs", problems)


# Journals without a payment: deposits, settlements, corrections.
def p10_other_journals(s: Snapshot) -> Result:
    problems = []
    by_journal = entries_by(s, "journal_id")
    posting_of = Counter(p.journal_id for p in s.postings)
    adjustment_of = {a.journal_id: a for a in s.adjustments}
    adjust_count = Counter(a.journal_id for a in s.adjustments)
    for j in s.journals.values():
        if j.payment_id is not None:
            continue
        lines = sorted((e.side, e.account_id, e.amount_paise) for e in by_journal.get(j.id, []))
        # A deposit: money from the central bank account to one customer.
        if j.kind == "OPENING_DEPOSIT":
            ok = (len(lines) == 2 and lines[0][0] == "C" and lines[1][0] == "D" and lines[1][1] == RBI and lines[0][2] == lines[1][2]
                  and s.accounts.get(lines[0][1]) is not None and s.accounts[lines[0][1]].kind != "SYSTEM")
            if not ok:
                problems.append(f"deposit journal {j.id} is not DR 1000 / CR one customer account: {lines}")
        # A settlement belongs to exactly one settlement posting.
        elif j.kind == "SETTLEMENT":
            if posting_of[j.id] != 1:
                problems.append(f"settlement journal {j.id} is recorded by {posting_of[j.id]} settlement postings")
        # A correction belongs to exactly one adjustment record.
        elif j.kind == "ADJUSTMENT":
            a = adjustment_of.get(j.id)
            if a is None or adjust_count[j.id] != 1:
                problems.append(f"adjustment journal {j.id} has {adjust_count[j.id]} adjustment records")
                continue
            want = sorted([("C", system_id(a.credit_code), a.amount_paise), ("D", system_id(a.debit_code), a.amount_paise)])
            if lines != want:
                problems.append(f"adjustment {a.reference}: journal lines {lines}, record says {want}")
        else:
            problems.append(f"journal {j.id} has no payment and an unknown kind {j.kind}")
    # And the other way round: every record has its journal.
    for p in s.postings:
        if s.journals.get(p.journal_id) is None or s.journals[p.journal_id].kind != "SETTLEMENT":
            problems.append(f"cycle {p.cycle}'s posting points at {p.journal_id}, which is not a SETTLEMENT journal")
    for a in s.adjustments:
        if s.journals.get(a.journal_id) is None or s.journals[a.journal_id].kind != "ADJUSTMENT":
            problems.append(f"adjustment {a.reference} points at {a.journal_id}, which is not an ADJUSTMENT journal")
    return _result("P10", "--", "Every journal without a payment is a valid deposit, settlement or adjustment", problems)


# The entries of each account are numbered 1, 2, 3... without a hole.
def p11_sequences(s: Snapshot) -> Result:
    problems = []
    for a, rows, _ in _walk_accounts(s):
        seqs = [e.account_seq for e in rows]
        if seqs != list(range(1, len(rows) + 1)):  # Must be exactly 1, 2, 3 ... n.
            missing = sorted(set(range(1, len(rows) + 1)) - {q for q in seqs if q is not None})
            problems.append(f"account {a.id}: sequence is not 1..{len(rows)} (missing {missing[:5]})")
        stored = s.balances.get(a.id)
        if stored is not None and stored[1] != len(rows):
            problems.append(f"account {a.id}: last_seq {stored[1]}, but it has {len(rows)} entries")
    # The bank's own accounts have no numbers, on purpose (see Decision 0005).
    for e in s.entries:
        a = s.accounts.get(e.account_id)
        if a is not None and a.kind == "SYSTEM" and e.account_seq is not None:
            problems.append(f"system account entry {e.id} has a sequence number")
    return _result("P11", "H10", "Every account's entry sequence is 1, 2, 3 ... with no gap", problems)


# Every entry has one event in the outbox.
def p12_outbox_complete(s: Snapshot) -> Result:
    title = "Every ledger change has its outbox event, and every event its change"
    if s.outbox_since is None:
        return _skip("P12", "H9", title, "the outbox (V5) is not installed in this database")
    problems = []
    entries = {e.id: e for e in s.entries}
    entry_events = Counter(o.entry_id for o in s.outbox if o.topic == "entries")
    for e in s.entries:
        if e.posted_at >= s.outbox_since and entry_events[e.id] != 1:
            problems.append(f"entry {e.id} has {entry_events[e.id]} outbox events (must be 1)")
    # And every event belongs to a real entry.
    for o in s.outbox:
        if o.topic == "entries":
            e = entries.get(o.entry_id)
            if e is None:
                problems.append(f"event {o.id} describes entry {o.entry_id}, which does not exist")
            elif (o.account_id, o.account_seq) != (e.account_id, e.account_seq):
                problems.append(f"event {o.id} says account {o.account_id} seq {o.account_seq}, entry says {e.account_id} seq {e.account_seq}")
    # The same for payments: as many events as state changes.
    pay_events = Counter(o.payment_id for o in s.outbox if o.topic == "payments")
    moves = Counter(t.payment_id for t in s.transitions if t.at >= s.outbox_since)
    for pid in set(pay_events) | set(moves):
        if pid not in s.payments:
            problems.append(f"{pay_events[pid]} payment events for payment {pid}, which does not exist")
        elif pay_events[pid] != moves[pid]:
            problems.append(f"payment {pid}: {moves[pid]} state changes but {pay_events[pid]} events")
    return _result("P12", "H9", title, problems, {"outbox_events": len(s.outbox)})


# The outbox against Kafka: nothing lost, nothing invented. Duplicates are allowed.
def p13_kafka_complete(s: Snapshot) -> Result:
    title = "Every outbox event reached Kafka, and Kafka holds no invented event"
    if s.kafka is None:
        return _skip("P13", "H9", title, "Kafka was not read (--skip kafka)")
    real = [k for k in s.kafka if k.event_type != FORGED]
    seen = Counter(k.event_id for k in real)
    outbox_ids = {o.id for o in s.outbox}
    lost = sorted(outbox_ids - set(seen))
    invented = sorted(set(seen) - outbox_ids)
    problems = [f"event {i} is committed in Postgres but missing from Kafka" for i in lost]
    problems += [f"event {i} is in Kafka but no outbox row made it" for i in invented]
    return _result("P13", "H9", title, problems, {
        "outbox_events": len(outbox_ids), "unique_kafka_events": len(seen),
        "duplicate_deliveries": sum(n - 1 for n in seen.values()),  # Allowed: delivery is at-least-once.
        "known_forged_test_events": len(s.kafka) - len(real)})


# Is the bank quiet? Otherwise the other checks could complain about things that are just on their way.
def p14_quiet(s: Snapshot) -> Result:
    problems = [f"payment {p.id} ({p.type}) is still PENDING" for p in s.payments.values() if p.state == "PENDING"]
    if s.switch is not None:
        problems += [f"inward {t.rrn} is still DELIVERING" for t in s.switch if t.status == "DELIVERING"]
    return _result("P14", "--", "Nothing is in flight, so the picture is final", problems)


# Our books against the network, for every RRN.
def p15_network_agrees(s: Snapshot) -> Result:
    title = "Ledger and network agree on every RRN, or a break explains why not"
    if s.switch is None:
        return _skip("P15", "--", title, "the switch was not read (--skip switch)")
    problems = []
    net = {t.rrn: t for t in s.switch}
    pays = {p.rrn: p for p in s.payments.values() if p.rrn}  # P07 reports any RRN shared by two payments.
    for rrn in set(net) | set(pays):
        p, t = pays.get(rrn), net.get(rrn)
        if (p is not None and p.state == "PENDING") or (t is not None and t.status == "DELIVERING"):
            continue  # Still in flight: P14 reports it.
        # Did the money move for us? Did it move for them?
        hawk_moved = p is not None and money_moved(p)
        net_moved = t is not None and t.status == "SUCCESS"
        same = hawk_moved == net_moved and (not hawk_moved or (t.amount_paise == p.amount_paise and t.direction == p.type))
        # They differ, and no break explains it: that is a real problem.
        if not same and not explained(s, rrn):
            problems.append(f"RRN {rrn}: Hawk {p.state if p else 'absent'} {p.amount_paise if p else ''}, "
                            f"network {t.status if t else 'absent'} {t.amount_paise if t else ''}, and no break")
    return _result("P15", "--", title, problems, {"rrns_compared": len(set(net) | set(pays))})


# Work out each settlement again from its file.
def p16_settlement_matches_files(s: Snapshot) -> Result:
    title = "Every settlement journal matches its file and the money prove matched"
    if s.switch is None:
        return _skip("P16", "--", title, "the switch was not read, so matching cannot be recomputed")
    problems = []
    files = {f.sha256: f for f in s.files}
    clean = clean_matched(s)
    by_journal = entries_by(s, "journal_id")
    for p in s.postings:
        f = files.get(p.file_sha256)
        if f is None or f.cycle != p.cycle:
            problems.append(f"cycle {p.cycle} was settled from file {p.file_sha256[:12]}, which was never imported for it")
            continue
        # Add up the file: everything, and the part that matches.
        lines = [ln for ln in s.lines if ln.sha256 == f.sha256]
        tot = Counter()
        for ln in lines:
            d = "out" if ln.direction == "OUTWARD" else "in"
            tot["file_" + d] += ln.amount_paise
            if ln.rrn in clean:
                tot["matched_" + d] += ln.amount_paise
        got = (p.file_outward, p.file_inward, p.matched_outward, p.matched_inward)
        want = (tot["file_out"], tot["file_in"], tot["matched_out"], tot["matched_in"])
        if got != want:
            problems.append(f"cycle {p.cycle}: posted file out/in, matched out/in = {got}; recomputed {want}")
        # The journal itself must follow the recipe (JournalRecipe.settlementCycle), line by line.
        effect = Counter()
        for e in by_journal.get(p.journal_id, []):
            effect[e.account_id] += e.amount_paise if e.side == "D" else -e.amount_paise  # + = debit.
        # What the journal must have moved on each of the bank's own accounts.
        net = p.file_outward - p.file_inward
        want_effect = {CLEARING: p.matched_outward, RECEIVABLE: -p.matched_inward, RBI: -net,
                       SUSPENSE: net - (p.matched_outward - p.matched_inward)}
        if {k: v for k, v in effect.items() if v} != {k: v for k, v in want_effect.items() if v}:
            problems.append(f"cycle {p.cycle}: settlement journal moves {dict(effect)}, the recipe says {want_effect}")
    posted = {p.file_sha256 for p in s.postings}
    problems += [f"cycle {f.cycle} was imported but never settled" for f in s.files if f.sha256 not in posted]
    return _result("P16", "--", title, problems, {"cycles_settled": len(s.postings)})


# What people have corrected on this account.
def _adjusted(s: Snapshot, code: str, normal: str) -> int:
    """How much adjustments moved one system account, signed by its normal side."""
    total = 0
    for a in s.adjustments:
        if a.debit_code == code:
            total += a.amount_paise if normal == "D" else -a.amount_paise
        if a.credit_code == code:
            total += a.amount_paise if normal == "C" else -a.amount_paise
    return total


# The strongest check: every paisa on the bank's own accounts must have a reason.
def p17_system_accounts_explained(s: Snapshot) -> Result:
    """
    H11, widened to every system account. Each balance must equal a list of real, named items:
      2200 Outward Clearing  = outward payments still holding money that no settled file has cleared
      1200 Inward Receivable = inward payments credited that no settled file has cleared
      1900 Suspense          = settled file lines prove could not cleanly match
      1000 RBI               = opening deposits minus what really moved at RBI per the network's files
      5100 / 4100            = only what adjustments wrote off
      every account          + whatever adjustments moved in or out of it
    """
    title = "Every system account's balance is explained to the paisa"
    if s.switch is None:
        return _skip("P17", "H11", title, "the switch was not read, so matching cannot be recomputed")
    cleared = cleared_rrns(s)
    posted = {p.cycle for p in s.postings}
    pays = list(s.payments.values())
    unmatched_file = sum((ln.amount_paise if ln.direction == "OUTWARD" else -ln.amount_paise)
                         for ln in s.lines if ln.cycle in posted and ln.rrn not in cleared)
    rbi_moves = sum((-ln.amount_paise if ln.direction == "OUTWARD" else ln.amount_paise)
                    for ln in s.lines if ln.cycle in posted)  # Money out of RBI is a credit to an asset.
    deposits = sum(e.amount_paise for e in s.entries
                   if e.account_id == RBI and e.side == "D"
                   and getattr(s.journals.get(e.journal_id), "kind", None) == "OPENING_DEPOSIT")
    # The reason for each account, worked out from single payments and lines.
    want = {
        CLEARING: sum(p.amount_paise for p in pays
                      if p.type == "OUTWARD" and p.state in MONEY_MOVED_OUT and p.rrn not in cleared),
        RECEIVABLE: sum(p.amount_paise for p in pays if p.type == "INWARD" and p.state == "POSTED" and p.rrn not in cleared),
        SUSPENSE: unmatched_file,
        RBI: deposits + rbi_moves,
    }
    problems, measured = [], {}
    for a in s.accounts.values():
        if a.kind != "SYSTEM":
            continue
        expected = want.get(a.id, 0) + _adjusted(s, a.code, a.normal_side)  # 4100, 5100: adjustments only.
        # The balance against the reason.
        actual = account_balance(s, a.id)
        measured[a.code] = {"balance": actual, "explained": expected, "difference": actual - expected}
        if actual != expected:
            problems.append(f"{a.code}: balance {actual} paise, items explain {expected}, difference {actual - expected}")
    return _result("P17", "H11", title, problems, measured)


# Nothing strange may remain without a break.
def p18_breaks_cover_unexplained(s: Snapshot) -> Result:
    title = "Every unexplained settlement line or overdue payment has a break"
    if s.switch is None:
        return _skip("P18", "H11", title, "the switch was not read, so matching cannot be recomputed")
    problems = []
    cleared = cleared_rrns(s)
    posted = {p.cycle for p in s.postings}
    for ln in s.lines:
        if ln.cycle in posted and ln.rrn not in cleared and not explained(s, ln.rrn):
            problems.append(f"cycle {ln.cycle} line {ln.rrn} ({ln.direction} {ln.amount_paise}) is unmatched and has no break")
    latest_cutoff = max((f.cutoff for f in s.files), default=None)
    net = {t.rrn: t for t in s.switch}
    # Payments that should have been in a file by now.
    for p in s.payments.values():
        t = net.get(p.rrn) if p.rrn else None
        due = t is not None and latest_cutoff is not None and t.created_at <= latest_cutoff  # A file should have had it.
        if money_moved(p) and due and p.rrn not in cleared and not explained(s, p.rrn):
            problems.append(f"{p.type} {p.rrn} ({p.amount_paise}) was due in a settled file, is not cleared, and has no break")
    return _result("P18", "H11", title, problems,
                   {"open_breaks": sum(1 for b in s.breaks.values() if b.state == "OPEN")})


# ---------------------------------------------------------------------------------------------
# Phase 7: the bronze lakehouse. Kafka is the truth bronze must copy; the judge's contract.py is the
# truth about which messages are poison. Bronze's own verdict is only ever COMPARED, never trusted.
# ---------------------------------------------------------------------------------------------
def _where(k: tuple) -> str:
    return f"{k[0]} partition {k[1]} offset {k[2]}"


# Why the lake checks cannot run, or None.
def _lake_skip(s: Snapshot) -> str | None:
    """Why the bronze checks cannot run, or None if they can."""
    if s.messages is None:
        return "Kafka was not read (--skip kafka), so there is nothing to compare bronze with"
    if s.bronze is None:
        return "bronze was not read (--skip bronze)"
    return None


# Is this message older than what Kafka still keeps, or newer than our picture?
def _in_kafka_range(s: Snapshot, k: tuple) -> str:
    """'kept' if Kafka still has this offset, 'newer' if it arrived after the Kafka read, 'older' if Kafka
    has already deleted it (retention). Only 'kept' offsets can be judged."""
    low, end = s.kafka_marks.get((k[0], k[1]), (0, 0))
    return "older" if k[2] < low else ("newer" if k[2] >= end else "kept")


# Kafka against bronze, message by message.
def p19_bronze_complete(s: Snapshot) -> Result:
    title = "Every Kafka message is in bronze exactly once, byte for byte"
    why = _lake_skip(s)
    if why:
        return _skip("P19", "H9", title, why)
    problems = list(s.lake_problems)  # e.g. a Parquet file holding fewer rows than its manifest says.
    copies = Counter((b.topic, b.partition, b.offset) for b in s.bronze)
    problems += [f"{_where(k)} is in bronze {n} times" for k, n in sorted(copies.items()) if n > 1]
    bronze = {(b.topic, b.partition, b.offset): b for b in s.bronze}
    kafka = {(m.topic, m.partition, m.offset): m for m in s.messages}
    # The fingerprints (hashes) show if a single byte differs.
    for k, m in sorted(kafka.items()):
        b = bronze.get(k)
        if b is None:
            problems.append(f"{_where(k)} is in Kafka but not in bronze")
        elif (b.key_fp, b.value_fp) != (m.key_fp, m.value_fp):
            problems.append(f"{_where(k)} differs between Kafka and bronze (bronze must hold it unchanged)")
    newer = older = 0
    # Rows in bronze that are not in our picture of Kafka.
    for k in sorted(set(bronze) - set(kafka)):
        place = _in_kafka_range(s, k)
        if place == "newer":
            newer += 1  # Bronze ran after our Kafka read: not part of this picture.
        elif place == "older":
            older += 1  # Kafka's retention already deleted it; bronze is now its only copy.
        else:
            problems.append(f"{_where(k)} is in bronze but Kafka never had it (invented)")
    return _result("P19", "H9", title, problems, {
        "kafka_messages": len(kafka), "bronze_rows": len(s.bronze), "bronze_newer_than_picture": newer,
        "bronze_older_than_kafka_keeps": older})


# Broken messages belong in quarantine, good ones do not.
def p20_poison_quarantined(s: Snapshot) -> Result:
    title = "Every poison message is in the DLQ with its reason, and no good event is"
    why = _lake_skip(s)
    if why:
        return _skip("P20", "--", title, why)
    problems = []
    bronze = {(b.topic, b.partition, b.offset): b for b in s.bronze}
    copies = Counter((d.topic, d.partition, d.offset) for d in s.dlq)
    problems += [f"{_where(k)} is in the DLQ {n} times" for k, n in sorted(copies.items()) if n > 1]
    dlq = {(d.topic, d.partition, d.offset): d for d in s.dlq}
    reasons: Counter = Counter()
    # The judge decides by itself if a message is broken, and compares.
    for m in s.messages:
        k = (m.topic, m.partition, m.offset)
        b, d = bronze.get(k), dlq.get(k)
        if b is not None and (b.reject_reason != m.reject_reason or b.valid != (m.reject_reason is None)):
            problems.append(f"{_where(k)}: bronze says {b.reject_reason or 'good'}, the judge says {m.reject_reason or 'good'}")
        if m.reject_reason is None:
            if d is not None:
                problems.append(f"{_where(k)} is a good event, but it was put in the DLQ ({d.reject_reason})")
            continue
        reasons[m.reject_reason.split(":")[0]] += 1
        if d is None:
            problems.append(f"{_where(k)} is poison ({m.reject_reason}) but is not in the DLQ")
        elif d.reject_reason != m.reject_reason or d.value_fp != m.value_fp:
            problems.append(f"{_where(k)}: the DLQ row says {d.reject_reason}, the judge says {m.reject_reason}, "
                            f"or its bytes differ")
    kafka = {(m.topic, m.partition, m.offset) for m in s.messages}
    for k in sorted(set(dlq) - kafka):
        if _in_kafka_range(s, k) == "kept":
            problems.append(f"{_where(k)} is in the DLQ but Kafka never had it")
    return _result("P20", "--", title, problems, {"poison_by_reason": dict(reasons), "dlq_rows": len(s.dlq)})


# ---------------------------------------------------------------------------------------------
# Phase 8: silver and gold. The LEDGER is the truth here (Postgres, read in one consistent transaction).
# The judge re-derives every silver row and every gold total from it on its own, and never looks at the
# pipeline's own quality checks (hawk.quality.checks).
# ---------------------------------------------------------------------------------------------
def _silver_skip(s: Snapshot) -> str | None:
    if s.silver_entries is None:
        return "the lake was not read (--skip lake)"
    return None


# Writes down one difference.
def _diff(problems: list[str], what: str, got, want) -> None:
    """Adds a problem when two values differ."""
    if got != want:
        problems.append(f"{what}: silver/gold has {got!r}, the ledger has {want!r}")


# Silver against the ledger, field by field.
def p21_silver_matches_ledger(s: Snapshot) -> Result:
    title = "Silver holds every ledger entry, payment event and payment once, field for field"
    why = _silver_skip(s)
    if why:
        return _skip("P21", "H9", title, why)
    problems: list[str] = []
    entries = {e.id: e for e in s.entries}
    # 1. Entries: exactly one silver row per entry EVENT in the outbox (the outbox is what was published).
    copies = Counter(r.event_id for r in s.silver_entries)
    problems += [f"entry event {k} is in silver {n} times" for k, n in sorted(copies.items()) if n > 1]
    by_entry = Counter(r.entry_id for r in s.silver_entries)
    problems += [f"ledger entry {k} is in silver {n} times" for k, n in sorted(by_entry.items()) if n > 1]
    silver = {r.event_id: r for r in s.silver_entries}
    published = {o.id: o for o in s.outbox if o.topic == "entries"}
    # Each published event must be there with exactly the same values.
    for eid, o in published.items():
        r, e = silver.get(eid), entries.get(o.entry_id)
        if r is None:
            problems.append(f"entry event {eid} (entry {o.entry_id}) is not in silver")
            continue
        if e is None:
            continue  # An outbox row without its entry is P12's finding; nothing to compare here.
        j = s.journals.get(e.journal_id)
        where = f"entry {e.id}"
        _diff(problems, f"{where} entry_id", r.entry_id, e.id)
        _diff(problems, f"{where} journal", r.journal_id, e.journal_id)
        _diff(problems, f"{where} journal kind", r.journal_kind, j.kind if j else None)
        _diff(problems, f"{where} payment", r.payment_id, j.payment_id if j else None)
        _diff(problems, f"{where} account", r.account_id, e.account_id)
        _diff(problems, f"{where} side", r.side, e.side)
        _diff(problems, f"{where} amount", r.amount_paise, e.amount_paise)
        _diff(problems, f"{where} account_seq", r.account_seq, e.account_seq)
        _diff(problems, f"{where} balance_after", r.balance_after, e.balance_after)
        _diff(problems, f"{where} time", r.occurred_at, e.posted_at)
        _diff(problems, f"{where} business date", r.business_date, business_date(e.posted_at))
        _diff(problems, f"{where} currency", r.currency, o.currency)  # Schema evolution: None before V8, INR after.
    problems += [f"silver entry {k} has no event in the outbox (invented)" for k in sorted(set(silver) - set(published))]
    # 2. Payment events: one silver row per payment event in the outbox.
    copies = Counter(r.event_id for r in s.silver_payment_events)
    problems += [f"payment event {k} is in silver {n} times" for k, n in sorted(copies.items()) if n > 1]
    # The same for the payment events.
    pev = {r.event_id: r for r in s.silver_payment_events}
    published = {o.id: o for o in s.outbox if o.topic == "payments"}
    for eid, o in published.items():
        r = pev.get(eid)
        if r is None:
            problems.append(f"payment event {eid} ({o.payment_id} -> {o.to_state}) is not in silver")
            continue
        where = f"payment event {eid}"
        _diff(problems, f"{where} payment", r.payment_id, o.payment_id)
        _diff(problems, f"{where} state", r.to_state, o.to_state)
        _diff(problems, f"{where} version", r.version, o.version)
        _diff(problems, f"{where} currency", r.currency, o.currency)
    problems += [f"silver payment event {k} is not in the outbox (invented)" for k in sorted(set(pev) - set(published))]
    # 3. Payments: one silver row per payment that has events, showing its CURRENT ledger state.
    copies = Counter(r.payment_id for r in s.silver_payments)
    problems += [f"payment {k} is in silver.payments {n} times" for k, n in sorted(copies.items()) if n > 1]
    # And for the payments.
    sp = {r.payment_id: r for r in s.silver_payments}
    with_events = {o.payment_id for o in published.values()}
    for pid in sorted(with_events):
        p, r = s.payments.get(pid), sp.get(pid)
        if p is None:
            continue  # An event for a payment the ledger lacks is P12's finding.
        if r is None:
            problems.append(f"payment {pid} is not in silver.payments")
            continue
        where = f"payment {pid}"
        _diff(problems, f"{where} type", r.payment_type, p.type)
        _diff(problems, f"{where} state", r.state, p.state)
        _diff(problems, f"{where} version", r.version, p.version)
        _diff(problems, f"{where} amount", r.amount_paise, p.amount_paise)
        _diff(problems, f"{where} accounts", (r.from_account, r.to_account), (p.from_account, p.to_account))
        _diff(problems, f"{where} rrn", r.rrn, p.rrn)
        _diff(problems, f"{where} created", r.created_at, p.created_at)
        _diff(problems, f"{where} business date", r.business_date,
              business_date(p.created_at) if p.created_at else None)
    problems += [f"silver payment {k} has no event in the outbox (invented)" for k in sorted(set(sp) - with_events)]
    return _result("P21", "H9", title, problems, {
        "silver_entries": len(s.silver_entries), "silver_payment_events": len(s.silver_payment_events),
        "silver_payments": len(s.silver_payments),
        "entries_with_currency": sum(1 for r in s.silver_entries if r.currency is not None)})


# The sums that a report stores.
def gold_totals(movement, flow, payments) -> dict:
    """The few numbers that sum up gold. Saved in every prove report (P22's measured values) so that
    `hawk lake timetravel <report>` can re-read the same snapshots later and get exactly these again."""
    return {"debit_paise": sum(g.debit_paise for g in movement), "credit_paise": sum(g.credit_paise for g in movement),
            "movement_rows": len(movement), "flow_rows": len(flow), "payment_rows": len(payments),
            "journals": sum(g.journals for g in flow), "payments": sum(g.payments for g in payments),
            "payment_paise": sum(g.amount_paise for g in payments),
            "days": len({g.business_date for g in movement} | {g.business_date for g in payments})}


# Compares two tables of totals, key by key.
def _compare(problems: list[str], name: str, gold: dict, ledger: dict) -> None:
    """Gold rows vs the judge's own totals, key by key: missing, extra or different."""
    for k in sorted(set(gold) | set(ledger), key=str):
        g, want = gold.get(k), ledger.get(k)
        if g is None:
            problems.append(f"{name} {k}: missing from gold (the ledger has {want})")
        elif want is None:
            problems.append(f"{name} {k}: in gold ({g}) but the ledger has nothing")
        elif g != want:
            problems.append(f"{name} {k}: gold has {g}, the ledger has {want}")


# Gold against the ledger. This is the end of the whole chain.
def p22_gold_equals_ledger(s: Snapshot) -> Result:
    title = "Gold totals equal ledger totals, to the paisa"
    why = _silver_skip(s)
    if why:
        return _skip("P22", "H12", title, why)
    problems: list[str] = []
    # Only ledger history that was PUBLISHED can be in the lake (entries older than the outbox never were).
    published = {o.entry_id for o in s.outbox if o.topic == "entries"}
    covered = [e for e in s.entries if e.id in published]
    # Gold rows must be unique per key, or the sums below would hide a double row.
    for name, rows, key in (("daily_account_movement", s.gold_movement, lambda g: (g.business_date, g.account_id)),
                            ("daily_money_flow", s.gold_flow, lambda g: (g.business_date, g.journal_kind)),
                            ("daily_payments", s.gold_payments, lambda g: (g.business_date, g.payment_type, g.state))):
        dup = [k for k, n in Counter(map(key, rows)).items() if n > 1]
        problems += [f"{name} {k} appears {Counter(map(key, rows))[k]} times" for k in dup]
    # 1. Per India business day and account: debits, credits and entry count.
    want = defaultdict(lambda: [0, 0, 0])
    # Work out every daily total again from the ledger.
    for e in covered:
        w = want[(business_date(e.posted_at), e.account_id)]
        w[0 if e.side == "D" else 1] += e.amount_paise
        w[2] += 1
    _compare(problems, "account day", {(g.business_date, g.account_id): (g.debit_paise, g.credit_paise, g.entries)
                                       for g in s.gold_movement}, {k: tuple(v) for k, v in want.items()})
    # 2. Per day and journal kind: journals, entries, debits, credits.
    flow = defaultdict(lambda: [set(), 0, 0, 0])
    # The same by kind of booking.
    for e in covered:
        j = s.journals.get(e.journal_id)
        f = flow[(business_date(e.posted_at), j.kind if j else None)]
        f[0].add(e.journal_id)
        f[1] += 1
        f[2 if e.side == "D" else 3] += e.amount_paise
    _compare(problems, "journal kind day", {(g.business_date, g.journal_kind): (g.journals, g.entries, g.debit_paise,
                                                                                 g.credit_paise) for g in s.gold_flow},
             {k: (len(v[0]), v[1], v[2], v[3]) for k, v in flow.items()})
    # 3. Per creation day, type and current state: payments and paise (payments that were published).
    with_events = {o.payment_id for o in s.outbox if o.topic == "payments"}
    # The same for payments.
    pays = defaultdict(lambda: [0, 0])
    for p in s.payments.values():
        if p.id in with_events and p.created_at is not None:
            w = pays[(business_date(p.created_at), p.type, p.state)]
            w[0] += 1
            w[1] += p.amount_paise
    _compare(problems, "payments day", {(g.business_date, g.payment_type, g.state): (g.payments, g.amount_paise)
                                        for g in s.gold_payments}, {k: tuple(v) for k, v in pays.items()})
    # 4. Every account's balance, summed from gold, equals the ledger's STORED balance (H12 in one line per
    #    account). Only for accounts whose whole history was published.
    unpublished = {e.account_id for e in s.entries if e.id not in published}
    # All days together must give today's balance.
    net = defaultdict(int)
    for g in s.gold_movement:
        acct = s.accounts.get(g.account_id)
        if acct is not None:
            net[g.account_id] += (g.debit_paise - g.credit_paise) * (1 if acct.normal_side == "D" else -1)
    checked = 0
    for aid, (stored, _seq) in sorted(s.balances.items()):
        if aid in unpublished:
            continue
        checked += 1
        if net.get(aid, 0) != stored:
            problems.append(f"account {aid}: gold sums to {net.get(aid, 0)} paise, the ledger's balance is {stored}")
    # 5. The books balance in gold too: total debits = total credits.
    totals = gold_totals(s.gold_movement, s.gold_flow, s.gold_payments)
    # And in gold, too, debits must equal credits.
    if totals["debit_paise"] != totals["credit_paise"]:
        problems.append(f"gold debits {totals['debit_paise']} != gold credits {totals['credit_paise']}")
    return _result("P22", "H12", title, problems, {**totals, "accounts_balanced": checked,
                                                   "entries_not_published": len(s.entries) - len(covered)})


CHECKS = [p01_journals_balanced, p02_positive_amounts, p03_balances_match_entries, p04_never_negative,
          p05_books_balance, p06_one_payment_per_key, p07_rrn_once, p08_legal_history, p09_journals_match_payments,
          p10_other_journals, p11_sequences, p12_outbox_complete, p13_kafka_complete, p14_quiet,
          p15_network_agrees, p16_settlement_matches_files, p17_system_accounts_explained, p18_breaks_cover_unexplained,
          p19_bronze_complete, p20_poison_quarantined, p21_silver_matches_ledger, p22_gold_equals_ledger]
NOT_BUILT: list[tuple[str, str, str]] = []  # Every invariant H1-H12 is checked since Phase 8.


# Runs all checks. If one crashes, it counts as failed, never as skipped.
def run_all(s: Snapshot) -> list[Result]:
    """Every check, in order. A check that crashes counts as a FAIL (a judge must never pass by accident)."""
    out = []
    for check in CHECKS:
        try:
            out.append(check(s))
        except Exception as ex:  # noqa: BLE001 - deliberately broad: any crash is a failure, with its reason.
            cid = check.__name__[:3].upper()
            out.append(Result(cid, "?", check.__name__, "FAIL", 1, [f"the check itself crashed: {ex!r}"]))
    return out
