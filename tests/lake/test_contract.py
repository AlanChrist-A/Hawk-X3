"""test_contract.py - the judge's poison detector gives the agreed verdict on every case (Phase 7).

What it proves:
  1. src/hawk/prove/contract.py returns exactly the verdict written in contract_cases.json for
     each good and poisoned message. The Spark bronze job's --selftest checks the SAME file, so
     when both pass, the two separately written validators agree on every listed case.
  2. The case list really covers every reason code (a list with no WRONG_TYPE case would prove nothing).
  3. contract.py refuses a schema that uses a rule word it does not check.
Run: uv run pytest tests/lake/test_contract.py -q   (no Docker needed; well under a second)
"""

from __future__ import annotations

import base64  # Raw-byte cases are stored as base64.
import json
from pathlib import Path

import pytest

from hawk.prove import contract

# The list of example events, good and broken, shared with the chaos test.
CASES = json.loads((Path(__file__).parent / "contract_cases.json").read_text(encoding="utf-8"))["cases"]


# Turns one example from the file into the raw bytes Kafka would deliver.
def raw(case: dict) -> bytes | None:
    """The exact Kafka bytes a case stands for."""
    if "value_b64" in case:
        return base64.b64decode(case["value_b64"])
    return None if case["value"] is None else case["value"].encode("utf-8")


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
# Every example must get exactly the answer written next to it.
def test_each_case_gets_its_agreed_verdict(case):
    assert contract.reject_reason(case["topic"], raw(case)) == case["expect"]


# Guards the list itself: each kind of mistake must appear in it at least once.
def test_the_cases_cover_every_reason_and_both_topics():
    reasons = {(c["expect"] or "GOOD").split(":")[0] for c in CASES}
    assert reasons == {"GOOD", "NOT_JSON", "NOT_OBJECT", "WRONG_TYPE", "MISSING", "BAD"}
    for topic in contract.TOPIC_SCHEMA:
        assert any(c["topic"] == topic and c["expect"] is None for c in CASES)  # A good event on each topic.
        assert any(c["topic"] == topic and c["expect"] for c in CASES)  # And a poisoned one.


# If someone writes a rule our checker does not know, it must refuse loudly, not ignore the rule.
def test_a_rule_word_it_does_not_check_is_refused(tmp_path, monkeypatch):
    bad = {"required": [], "properties": {"event_type": {"const": "x"}, "note": {"type": "string", "maxLength": 3}}}
    # Use a small made-up schema file instead of the real one.
    (tmp_path / "s.json").write_text(json.dumps(bad))
    monkeypatch.setattr(contract, "SCHEMAS", tmp_path)
    monkeypatch.setitem(contract.TOPIC_SCHEMA, "t", "s.json")
    # The schemas are remembered after the first read. Forget them, so the made-up one is read.
    contract.schema_for.cache_clear()
    try:
        with pytest.raises(ValueError, match="maxLength"):
            contract.reject_reason("t", b"{}")
    finally:
        contract.schema_for.cache_clear()  # The real schemas again for the other tests.
