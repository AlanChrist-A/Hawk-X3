"""snapshot.py - the plain data `hawk prove` judges: one frozen picture of every source.

What this file does: defines small read-only records (an account, an entry, a payment, a Kafka
  event...) and the Snapshot that holds all of them.
Why plain data: the checks (checks.py) are pure functions over a Snapshot. They never talk to a
  database or the network, so tests can build a tiny Snapshot by hand, break ONE thing in it and
  confirm the right check fails (tests/prove/test_checks.py). sources.py fills a Snapshot from
  the real Postgres, switch and Kafka.
Safe to change: add fields when a phase adds data to judge (Phase 8 added silver and gold for P21/P22).
"""

from __future__ import annotations  # Modern type hints.

from dataclasses import dataclass, field  # Small record classes.
from datetime import date, datetime  # Timestamps from Postgres and the switch; business dates (Phase 8).

# System account ids end in their 4-digit code (SystemAccount.java), e.g. 2200 -> ...000000002200.
def system_id(code: str) -> str:
    """The fixed id of a system account, from its code."""
    return f"00000000-0000-0000-0000-00000000{code}"


# The ids of the bank's own accounts.
RBI, RECEIVABLE, SUSPENSE, CLEARING = (system_id(c) for c in ("1000", "1200", "1900", "2200"))
GAIN, LOSS = system_id("4100"), system_id("5100")


@dataclass(frozen=True)
# From here on: one small class for each kind of row. They only hold data.
class Account:
    id: str
    code: str | None  # '2200' for system accounts, None for customers and merchants.
    kind: str  # CUSTOMER, MERCHANT or SYSTEM.
    normal_side: str  # 'D' or 'C': the side that makes the balance go UP.


@dataclass(frozen=True)
# One booking with two or more lines.
class Journal:
    id: str
    payment_id: str | None  # None for deposits, settlement and adjustments.
    kind: str  # Recipe name, e.g. ON_US, OUTWARD_DEBIT, SETTLEMENT.


@dataclass(frozen=True)
# One line in the books.
class Entry:
    id: str
    journal_id: str
    account_id: str
    side: str  # 'D' or 'C'.
    amount_paise: int
    account_seq: int | None  # 1, 2, 3 ... per customer/merchant account; None on system accounts.
    balance_after: int | None  # Balance right after this line (None on system accounts).
    posted_at: datetime


@dataclass(frozen=True)
# One payment.
class Payment:
    id: str
    type: str  # ON_US, OUTWARD or INWARD.
    state: str  # PENDING, POSTED, FAILED, REVERSED or REFUNDED.
    amount_paise: int
    from_account: str | None
    to_account: str | None
    rrn: str | None  # Network reference (None for on-us).
    original_payment_id: str | None  # For an inward refund: the outward payment it returns.
    version: int = 0  # Phase 8: bumped on every state change (silver must hold the same).
    created_at: datetime | None = None  # Phase 8: decides which gold day the payment counts on.


@dataclass(frozen=True)
# One change of state.
class Transition:
    payment_id: str
    from_state: str | None  # None = the payment was created.
    to_state: str
    at: datetime
    id: str  # Tie-breaker when two moves share a timestamp.


@dataclass(frozen=True)
# One event waiting in the outbox.
class OutboxEvent:
    id: str  # The event_id.
    topic: str  # 'entries' or 'payments'.
    entry_id: str | None  # For entry events: which ledger line it describes.
    payment_id: str | None  # For payment events: which payment changed.
    account_id: str | None  # For entry events.
    account_seq: int | None  # For entry events on customer/merchant accounts.
    to_state: str | None = None  # Phase 8, payment events: the state it moved to.
    version: int | None = None  # Phase 8, payment events: the payment's version after the move.
    currency: str | None = None  # Phase 8: "INR" on events written since Flyway V8, None before.


@dataclass(frozen=True)
# One event as Kafka has it.
class KafkaEvent:
    event_id: str
    topic: str  # Full Kafka topic name, e.g. hawk.ledger.entries.v1.
    event_type: str  # e.g. ledger.entry.posted, or test.forged (Phase 4's deliberate gap).


@dataclass(frozen=True)
# One raw message with the fingerprints of its bytes.
class KafkaMessage:
    """One raw Kafka message, good or bad, for the bronze checks (P19, P20). Phase 7."""
    topic: str
    partition: int
    offset: int  # (topic, partition, offset) = the message's identity.
    key_fp: str  # sha256 of the key bytes ("none" = no key). Comparing fingerprints = comparing bytes.
    value_fp: str  # sha256 of the value bytes.
    reject_reason: str | None  # The JUDGE's verdict (contract.py): None = a good event.


@dataclass(frozen=True)
# One row of bronze.
class BronzeRow:
    """One row of hawk.bronze.events, as the judge read it from the Parquet files."""
    topic: str
    partition: int
    offset: int
    key_fp: str
    value_fp: str
    valid: bool | None  # The bronze JOB's verdict.
    reject_reason: str | None


@dataclass(frozen=True)
# One row of the quarantine.
class DlqRow:
    """One row of hawk.bronze.dlq (a quarantined poison message)."""
    topic: str
    partition: int
    offset: int
    value_fp: str
    reject_reason: str | None


# ---- Phase 8: silver and gold, as the judge read them from the Iceberg files (lakeread.read_silver_gold).
@dataclass(frozen=True)
# One row of silver.entries. The names are the column names.
class SilverEntry:
    event_id: str
    entry_id: str
    journal_id: str
    journal_kind: str | None
    payment_id: str | None
    account_id: str
    account_seq: int | None
    side: str
    amount_paise: int
    balance_after: int | None
    occurred_at: datetime | None
    business_date: date | None
    currency: str | None  # None on rows from before V8, or before silver had the column.


@dataclass(frozen=True)
# One row of silver.payment_events.
class SilverPaymentEvent:
    event_id: str
    payment_id: str
    to_state: str
    version: int
    currency: str | None


@dataclass(frozen=True)
# One row of silver.payments.
class SilverPayment:
    payment_id: str
    payment_type: str
    state: str
    version: int
    amount_paise: int
    from_account: str | None
    to_account: str | None
    rrn: str | None
    created_at: datetime | None
    business_date: date | None


@dataclass(frozen=True)
# Gold: what one account moved on one day.
class GoldMovement:
    business_date: date
    account_id: str
    debit_paise: int
    credit_paise: int
    entries: int


@dataclass(frozen=True)
# Gold: money by kind of booking and day.
class GoldFlow:
    business_date: date
    journal_kind: str | None
    journals: int
    entries: int
    debit_paise: int
    credit_paise: int


@dataclass(frozen=True)
# Gold: payments by day, type and state.
class GoldPayments:
    business_date: date
    payment_type: str
    state: str
    payments: int
    amount_paise: int


@dataclass(frozen=True)
# One payment as the network knows it.
class SwitchTxn:
    """One row of the network's log (the switch's GET /sim/admin/truth)."""
    rrn: str
    direction: str  # OUTWARD or INWARD, from Hawk's point of view.
    status: str  # SUCCESS, FAILED, VOIDED or DELIVERING.
    amount_paise: int | None
    created_at: datetime


@dataclass(frozen=True)
# One settlement file.
class SettlementFile:
    sha256: str
    cycle: int
    cutoff: datetime  # Network time the cycle closed.


@dataclass(frozen=True)
# One line of it.
class FileLine:
    sha256: str
    cycle: int
    rrn: str
    direction: str
    amount_paise: int


@dataclass(frozen=True)
# One settlement as it was booked.
class Posting:
    """settlement_postings: the ledger's record that one cycle was settled."""
    cycle: int
    file_sha256: str
    journal_id: str
    matched_outward: int
    matched_inward: int
    file_outward: int
    file_inward: int


@dataclass(frozen=True)
# One correction by a person.
class Adjustment:
    reference: str
    journal_id: str
    debit_code: str
    credit_code: str
    amount_paise: int


@dataclass(frozen=True)
# One open question of the reconciliation.
class Break:
    rrn: str
    break_type: str
    state: str  # OPEN, AUTO_CLEARED, ADJUSTED or WRITTEN_OFF.


@dataclass
# The whole picture. None = this source was not read, which is different from "empty".
class Snapshot:
    """Everything prove looks at. Postgres parts come from ONE read-only, repeatable-read transaction."""
    accounts: dict[str, Account] = field(default_factory=dict)
    balances: dict[str, tuple[int, int]] = field(default_factory=dict)  # account_id -> (balance_paise, last_seq).
    journals: dict[str, Journal] = field(default_factory=dict)
    entries: list[Entry] = field(default_factory=list)
    payments: dict[str, Payment] = field(default_factory=dict)
    transitions: list[Transition] = field(default_factory=list)
    idempotency: list[tuple[str, str | None]] = field(default_factory=list)  # (key, payment_id or None while running).
    outbox: list[OutboxEvent] = field(default_factory=list)
    outbox_since: datetime | None = None  # When the outbox was installed (V5). Older history has no events.
    files: list[SettlementFile] = field(default_factory=list)
    lines: list[FileLine] = field(default_factory=list)
    postings: list[Posting] = field(default_factory=list)
    adjustments: list[Adjustment] = field(default_factory=list)
    breaks: dict[str, Break] = field(default_factory=dict)  # rrn -> break.
    switch: list[SwitchTxn] | None = None  # None = this source was skipped.
    kafka: list[KafkaEvent] | None = None  # None = this source was skipped. Duplicates are kept (at-least-once).
    # Phase 7. Every raw message (good AND poison), and each partition's (first, end) offsets at read time.
    messages: list[KafkaMessage] | None = None
    kafka_marks: dict[tuple[str, int], tuple[int, int]] = field(default_factory=dict)
    bronze: list[BronzeRow] | None = None  # None = bronze was not read (skipped, or Kafka was skipped).
    dlq: list[DlqRow] | None = None
    lake_problems: list[str] = field(default_factory=list)  # Damage found in the Iceberg files themselves.
    # Phase 8. None = the lake was not read (--skip lake).
    silver_entries: list[SilverEntry] | None = None
    silver_payment_events: list[SilverPaymentEvent] | None = None
    silver_payments: list[SilverPayment] | None = None
    gold_movement: list[GoldMovement] | None = None
    gold_flow: list[GoldFlow] | None = None
    gold_payments: list[GoldPayments] | None = None
    info: dict = field(default_factory=dict)  # Where and when the picture was taken (for the report).
