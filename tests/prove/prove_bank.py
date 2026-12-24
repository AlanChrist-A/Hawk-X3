"""prove_bank.py - builds a tiny, fully correct bank as a Snapshot, by hand, for the prove tests.

What this file does: tiny_bank() returns a Snapshot that should pass EVERY check:
  two customers A and B with opening deposits (A 10,000, B 5,000 paise)
  ON_US      A -> B 1,000                      POSTED
  OUTWARD    A 2,000, RRN R1, network SUCCESS  POSTED   (settled in cycle 1)
  OUTWARD    B 500,   RRN R2, network FAILED   REVERSED (debited, then given back)
  INWARD     B 700,   RRN R3, network SUCCESS  POSTED   (settled in cycle 1)
  cycle 1 file: R1 out 2,000, R3 in 700, plus R9 out 300 that nobody can explain
              -> settlement journal clears R1 and R3, puts 300 in 1900 Suspense
  break R9 UNKNOWN_SETTLEMENT, written off: DR 5100 / CR 1900 300
  every entry and every state change has its outbox event, and Kafka has them all.
  Phase 7: Kafka also holds ONE poison message (not JSON). Bronze holds every message unchanged,
  and the DLQ holds the poison one with the reason NOT_JSON.
  Phase 8: the bank starts at 23:59:40 India time, so its history crosses India's midnight (two business
  days, one UTC day). Events from the ON_US payment onward carry currency INR (as if Flyway V8 ran
  there: schema evolution). Silver and gold are built from the ledger the way a correct pipeline would.
Why by hand: each test then breaks exactly ONE thing and checks that the right check fails.
Expected balances (worked out on paper, also in docs/PHASE6_RESULTS.md):
  A 7,000   B 6,700   1000 RBI 13,400   2200 0   1200 0   1900 0   5100 300
"""

from __future__ import annotations

import itertools  # Simple counters for ids.
from datetime import datetime, timedelta, timezone

from collections import defaultdict  # Gold sums.

from hawk.prove.checks import business_date  # The India calendar day (same rule as the lake).
from hawk.prove.snapshot import (CLEARING, LOSS, RBI, RECEIVABLE, SUSPENSE, Account, Adjustment, Break, BronzeRow,
                                 DlqRow, Entry, FileLine, GoldFlow, GoldMovement, GoldPayments, Journal, KafkaEvent,
                                 KafkaMessage, OutboxEvent, Payment, Posting, SettlementFile, SilverEntry,
                                 SilverPayment, SilverPaymentEvent, Snapshot, SwitchTxn, Transition, system_id)

# Two customers, A and B.
A, B = "aaaaaaaa-0000-0000-0000-00000000000a", "bbbbbbbb-0000-0000-0000-00000000000b"
T0 = datetime(2026, 12, 5, 18, 29, 40, tzinfo=timezone.utc)  # 23:59:40 in India. Every row gets a later time.


# Builds a small, correct bank in memory. The tests then damage it.
class Builder:
    """Writes rows the way the ledger's triggers would: sequence numbers, balance_after, outbox events."""

    def __init__(self) -> None:
        self.s = Snapshot(outbox_since=T0)
        self.n = itertools.count(1)  # For unique ids and increasing times.
        self.currency: str | None = None  # Phase 8: "INR" once "V8" has run (set in tiny_bank).
        # The bank's own accounts, each with its normal side (D = debit, C = credit).
        for code, side in (("1000", "D"), ("1200", "D"), ("1900", "D"), ("2200", "C"), ("4100", "C"), ("5100", "D")):
            self.s.accounts[system_id(code)] = Account(system_id(code), code, "SYSTEM", side)
        for acct in (A, B):
            self.s.accounts[acct] = Account(acct, None, "CUSTOMER", "C")  # Customer money is a liability.
            self.s.balances[acct] = (0, 0)

    # Every call is a little later than the one before.
    def now(self) -> datetime:
        return T0 + timedelta(seconds=next(self.n))

    # A new unique name each time.
    def uid(self, prefix: str) -> str:
        return f"{prefix}-{next(self.n)}"

    # The usual case: one debit and one credit.
    def journal(self, kind: str, payment_id: str | None, debit: str, credit: str, amount: int) -> str:
        """A two-line journal (most recipes)."""
        return self.journal_lines(kind, payment_id, [("D", debit, amount), ("C", credit, amount)])

    # A journal with any number of lines.
    def journal_lines(self, kind: str, payment_id: str | None, lines: list[tuple[str, str, int]]) -> str:
        jid = self.uid("j")
        self.s.journals[jid] = Journal(jid, payment_id, kind)
        for side, acct, amount in lines:
            a = self.s.accounts[acct]
            seq = after = None
            if a.kind != "SYSTEM":  # What the V2 trigger does: bump the balance and the sequence.
                # Only customer accounts keep a running balance and a line number.
                bal, last = self.s.balances[acct]
                bal += amount if side == a.normal_side else -amount
                seq, after = last + 1, bal
                self.s.balances[acct] = (bal, seq)
            eid = self.uid("e")
            # Save the line. Its event follows right after.
            self.s.entries.append(Entry(eid, jid, acct, side, amount, seq, after, self.now()))
            self.s.outbox.append(OutboxEvent(self.uid("ev"), "entries", eid, None, acct, seq,  # The V5/V8 trigger.
                                             currency=self.currency))
        return jid

    # A payment with its whole life: every state it went through.
    def payment(self, pid: str, ptype: str, states: list[str], amount: int, frm: str | None, to: str | None,
                rrn: str | None = None, key: bool = True) -> None:
        """A payment that went through `states` in order (first = the state it was created in)."""
        prev, created = None, None
        for version, st in enumerate(states):  # Version 0 at creation, +1 per move.
            at = self.now()
            created = created or at
            self.s.transitions.append(Transition(pid, prev, st, at, self.uid("t")))
            self.s.outbox.append(OutboxEvent(self.uid("ev"), "payments", None, pid, None, None, st, version,
                                             self.currency))  # One event per move.
            prev = st
        self.s.payments[pid] = Payment(pid, ptype, states[-1], amount, frm, to, rrn, None, len(states) - 1, created)
        if key:
            self.s.idempotency.append((f"key-{pid}", pid))


# The complete story: deposits, one payment of each kind, a settlement and a correction.
def tiny_bank() -> Snapshot:
    b = Builder()
    s = b.s
    # Opening deposits: the money enters the bank.
    b.journal("OPENING_DEPOSIT", None, RBI, A, 10_000)
    b.journal("OPENING_DEPOSIT", None, RBI, B, 5_000)
    b.currency = "INR"  # "Flyway V8" from here on: every later event carries the new optional field.
    # A pays B inside the bank.
    b.payment("p-onus", "ON_US", ["POSTED"], 1_000, A, B)
    b.journal("ON_US", "p-onus", A, B, 1_000)
    # A pays someone at another bank, and it works.
    b.payment("p-r1", "OUTWARD", ["PENDING", "POSTED"], 2_000, A, None, "R1")
    b.journal("OUTWARD_DEBIT", "p-r1", A, CLEARING, 2_000)
    # B tries the same, it is refused, and the money comes back.
    b.payment("p-r2", "OUTWARD", ["PENDING", "REVERSED"], 500, B, None, "R2")
    b.journal("OUTWARD_DEBIT", "p-r2", B, CLEARING, 500)
    b.journal("OUTWARD_REVERSAL", "p-r2", CLEARING, B, 500)
    b.payment("p-r3", "INWARD", ["POSTED"], 700, None, B, "R3", key=False)  # Inward: no idempotency key.
    b.journal("INWARD_CREDIT", "p-r3", RECEIVABLE, B, 700)
    # What the network remembers.
    s.switch = [SwitchTxn("R1", "OUTWARD", "SUCCESS", 2_000, b.now()), SwitchTxn("R2", "OUTWARD", "FAILED", 500, b.now()),
                SwitchTxn("R3", "INWARD", "SUCCESS", 700, b.now())]
    # Cycle 1 closes after all three payments.
    s.files = [SettlementFile("sha1", 1, b.now())]
    # What the settlement file says.
    s.lines = [FileLine("sha1", 1, "R1", "OUTWARD", 2_000), FileLine("sha1", 1, "R3", "INWARD", 700),
               FileLine("sha1", 1, "R9", "OUTWARD", 300)]
    # Settlement: matched out 2,000 in 700; file out 2,300 in 700 -> RBI pays 1,600, suspense takes 300.
    jid = b.journal_lines("SETTLEMENT", None, [("D", CLEARING, 2_000), ("C", RECEIVABLE, 700),
                                                ("C", RBI, 1_600), ("D", SUSPENSE, 300)])
    s.postings = [Posting(1, "sha1", jid, 2_000, 700, 2_300, 700)]
    # One line in the file that nobody knows, already written off.
    s.breaks = {"R9": Break("R9", "UNKNOWN_SETTLEMENT", "WRITTEN_OFF")}
    jid = b.journal("ADJUSTMENT", None, LOSS, SUSPENSE, 300)
    s.adjustments = [Adjustment("BRK-R9-UNKNOWN_SETTLEMENT", jid, "5100", "1900", 300)]
    s.kafka = [KafkaEvent(o.id, f"hawk.ledger.{o.topic}.v1", "x") for o in s.outbox]  # Everything arrived.
    add_lake(s)
    add_silver_gold(s)
    return s


# Copies the events into a make-believe Kafka and bronze layer.
def add_lake(s: Snapshot) -> None:
    """Phase 7: the raw messages behind s.kafka (one partition per topic, offsets 0, 1, 2 ...), one poison
    message at the end of the entries topic, a bronze copy of every message and the DLQ row for the poison."""
    next_offset: dict[str, int] = {}
    msgs = []
    for k in s.kafka:
        off = next_offset.get(k.topic, 0)
        next_offset[k.topic] = off + 1
        msgs.append(KafkaMessage(k.topic, 0, off, f"key-{k.event_id}", f"value-{k.event_id}", None))
    # Plus one broken message, so that the quarantine is not empty.
    poison_topic = "hawk.ledger.entries.v1"
    off = next_offset.get(poison_topic, 0)
    next_offset[poison_topic] = off + 1
    msgs.append(KafkaMessage(poison_topic, 0, off, "none", "value-of-garbage", "NOT_JSON"))
    s.messages = msgs
    s.kafka_marks = {(t, 0): (0, n) for t, n in next_offset.items()}  # (first kept, end) per partition.
    # Bronze keeps everything, good and broken.
    s.bronze = [BronzeRow(m.topic, m.partition, m.offset, m.key_fp, m.value_fp, m.reject_reason is None,
                          m.reject_reason) for m in msgs]
    # dlq = the quarantine for broken events.
    s.dlq = [DlqRow(m.topic, m.partition, m.offset, m.value_fp, m.reject_reason) for m in msgs if m.reject_reason]


# Works out the cleaned layer (silver) and the daily totals (gold) in the simplest way.
def add_silver_gold(s: Snapshot) -> None:
    """Phase 8: silver and gold exactly as a correct pipeline builds them from the published events."""
    entries, journals = {e.id: e for e in s.entries}, s.journals
    s.silver_entries, s.silver_payment_events = [], []
    for o in s.outbox:
        if o.topic == "entries":
            e = entries.get(o.entry_id)
            if e is None:
                continue  # The entry was deleted by a test's corruption: its event has no row to copy here.
            j = journals[e.journal_id]
            s.silver_entries.append(SilverEntry(o.id, e.id, e.journal_id, j.kind, j.payment_id, e.account_id,
                                                e.account_seq, e.side, e.amount_paise, e.balance_after, e.posted_at,
                                                business_date(e.posted_at), o.currency))
        else:
            s.silver_payment_events.append(SilverPaymentEvent(o.id, o.payment_id, o.to_state, o.version, o.currency))
    published = {o.payment_id for o in s.outbox if o.topic == "payments"}
    s.silver_payments = [SilverPayment(p.id, p.type, p.state, p.version, p.amount_paise, p.from_account,
                                       p.to_account, p.rrn, p.created_at, business_date(p.created_at))
                         for p in s.payments.values() if p.id in published]
    # Three totals: per account, per kind of journal, per payment state.
    move, flow, pays = defaultdict(lambda: [0, 0, 0]), defaultdict(lambda: [set(), 0, 0, 0]), defaultdict(lambda: [0, 0])
    for r in s.silver_entries:
        m, f = move[(r.business_date, r.account_id)], flow[(r.business_date, r.journal_kind)]
        m[0 if r.side == "D" else 1] += r.amount_paise
        m[2] += 1
        f[0].add(r.journal_id)
        f[1] += 1
        f[2 if r.side == "D" else 3] += r.amount_paise
    for p in s.silver_payments:
        w = pays[(p.business_date, p.payment_type, p.state)]
        w[0] += 1
        w[1] += p.amount_paise
    # Turn the totals into rows.
    s.gold_movement = [GoldMovement(d, a, *v) for (d, a), v in move.items()]
    s.gold_flow = [GoldFlow(d, k, len(v[0]), v[1], v[2], v[3]) for (d, k), v in flow.items()]
    s.gold_payments = [GoldPayments(d, t, st, *v) for (d, t, st), v in pays.items()]
