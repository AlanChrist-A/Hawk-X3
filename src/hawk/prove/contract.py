"""contract.py - the JUDGE's own answer to "is this Kafka message a real Hawk event, or poison?" (Phase 7).

What this file does:
  reject_reason(topic, value) returns None for a good event, or a short reason code for a bad
  ("poison") message. The rules come from the event contracts in schemas/events/*.json.
Why the judge has its OWN validator: the Spark bronze job (src/hawk/lake/bronze_job.py) also sorts
  messages into good and poison, and sends the poison to the DLQ. If prove re-used that code, a
  bug in it would fool both. So the two are written separately, in different languages (Python
  here, Spark SQL there), and tests/lake/contract_cases.json is the one list both must agree on.
  P20 then compares the bronze job's verdict on EVERY real message with this one.
Reason codes, checked in THIS order (the first problem found is the reason):
  NOT_JSON        no value, not UTF-8, not valid JSON (NaN, a key used twice and a cut-off text count)
  NOT_OBJECT      valid JSON, but not a {...} object
  WRONG_TYPE      event_type is missing, or is not the type this topic carries
  MISSING:<f>     a required field is missing or null (fields checked in the schema's "required" order)
  BAD:<f>         a field breaks its rule (type, const, enum, minimum; checked in "properties" order)
Fields the schema does not list are allowed: adding an optional field is safe schema evolution.
"Whole number" means a JSON integer that fits in 64 bits (Postgres BIGINT). 1.0, 1e2, "1" and true
  are not whole numbers.
Safe to change: nothing here without changing bronze_job.py the same way and adding a case to
  tests/lake/contract_cases.json.
"""

from __future__ import annotations  # Modern type hints.

import json  # Parsing messages and the schema files.
from functools import cache  # Read each schema file once.
from pathlib import Path  # Where the schemas are.

# The folder with the event contracts.
SCHEMAS = Path(__file__).resolve().parents[3] / "schemas" / "events"
# Topic -> the contract it carries. CHANGE ME when a new topic or version is added.
TOPIC_SCHEMA = {
    "hawk.ledger.entries.v1": "ledger.entry.posted.v1.json",
    "hawk.ledger.payments.v1": "payment.state.changed.v1.json",
}
SUPPORTED = {"type", "const", "enum", "minimum", "description"}  # Schema words this validator understands.
INT64 = (-(2**63), 2**63 - 1)  # The range of a Postgres BIGINT.


# Raised when something is not proper JSON.
class _NotJson(ValueError):
    """Raised while parsing when the text is JSON-like but not strict JSON."""


@cache
# Loads a contract and refuses rules that this code does not know.
def schema_for(topic: str) -> dict:
    """The JSON Schema for a topic. CAREFUL: refuses a schema that uses a word this file does not check,
    so nobody believes a rule is enforced when it is not."""
    schema = json.loads((SCHEMAS / TOPIC_SCHEMA[topic]).read_text(encoding="utf-8"))
    for name, rule in schema["properties"].items():
        unknown = set(rule) - SUPPORTED
        if unknown:
            raise ValueError(f"{TOPIC_SCHEMA[topic]}: field {name} uses {sorted(unknown)}, which contract.py does not check")
    return schema


# {"a": 1, "a": 2} is ambiguous, so we refuse it.
def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    """json.loads keeps the LAST of two equal keys without a word. A message like that is ambiguous, so reject it."""
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise _NotJson("a key appears twice")
    return dict(pairs)


# NaN and Infinity are not JSON.
def _reject_constant(word: str) -> None:
    """Python's json accepts NaN and Infinity, which are not JSON. Reject them."""
    raise _NotJson(f"{word} is not JSON")


# Bytes -> Python value, strictly.
def parse(value: bytes | None) -> object:
    """Strict JSON from raw Kafka bytes. Raises _NotJson for anything that is not strict JSON."""
    if value is None:
        raise _NotJson("the message has no value")
    try:
        text = value.decode("utf-8")  # Strict: any byte that is not UTF-8 fails here.
        return json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as ex:  # JSONDecodeError is a ValueError, so check it first.
        raise _NotJson(str(ex)) from ex


# True for whole numbers. In Python True counts as 1, so bool must be excluded.
def is_whole(v: object) -> bool:
    """A JSON integer that fits in 64 bits. bool is excluded on purpose (in Python, True == 1)."""
    return type(v) is int and INT64[0] <= v <= INT64[1]


# Does the value have this type?
def _is_type(v: object, t: str) -> bool:
    """One JSON Schema type word."""
    if t == "string":
        return isinstance(v, str)
    if t == "integer":
        return is_whole(v)
    if t == "null":
        return v is None
    raise ValueError(f"contract.py does not check the type {t!r}")


# Does the value follow all rules of this field?
def _follows(v: object, rule: dict) -> bool:
    """True if a PRESENT value follows its field's rule."""
    if "type" in rule:
        types = rule["type"] if isinstance(rule["type"], list) else [rule["type"]]
        if not any(_is_type(v, t) for t in types):
            return False
    # Exactly this value.
    if "const" in rule:
        c = rule["const"]
        if type(v) is not type(c) or v != c:  # 1 must be the whole number 1, not 1.0 or True.
            return False
    if "enum" in rule and not (isinstance(v, str) and v in rule["enum"]):  # Our enums are all text.
        return False
    if "minimum" in rule and not (is_whole(v) and v >= rule["minimum"]):
        return False
    return True


# The reason why a message is broken, or None if it is good.
def reject_reason(topic: str, value: bytes | None) -> str | None:
    """None = a good event. Otherwise the reason code (see the top of this file)."""
    schema = schema_for(topic)
    try:
        doc = parse(value)
    except _NotJson:
        return "NOT_JSON"
    if not isinstance(doc, dict):
        return "NOT_OBJECT"
    if doc.get("event_type") != schema["properties"]["event_type"]["const"]:
        return "WRONG_TYPE"  # Missing, a number, Phase 4's test.forged, or the other topic's type.
    # Then the required fields, then the type of every field.
    for name in schema["required"]:
        if doc.get(name) is None:  # Missing and JSON null are the same problem here.
            return f"MISSING:{name}"
    for name, rule in schema["properties"].items():
        if name in doc and not _follows(doc[name], rule):
            return f"BAD:{name}"
    return None
