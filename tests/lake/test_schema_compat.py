"""test_schema_compat.py - a contract change must never break events that are already in Kafka (Phase 8).

The rule written in every schema's title: within one version (v1) you may only ADD optional fields.
Renaming, removing, re-typing or newly requiring a field needs a NEW schema and a NEW topic (v2).
Why it matters: Kafka, bronze and silver keep old events forever. If v1 changed under them, an event
  that was valid yesterday would be called poison today, and silver could no longer read its history.

What it proves, for each contract (schemas/events/*.json) against its frozen first version
(tests/lake/schema_baseline/*.json, copied before Phase 8's V8 added `currency`):
  1. No field was removed, and every old field keeps EXACTLY its old rule (type, const, enum, minimum).
  2. The required list did not change (a newly required field would turn every old event into poison).
  3. Every field added since is optional, and both validators can check it.
  4. Every GOOD event in the agreed case file that does not use a new field is still good: old events stay valid.
CAREFUL: never edit the baseline to make this test pass. If a change really breaks v1, make a v2 contract.
Run: uv run pytest tests/lake/test_schema_compat.py -q   (no Docker needed)
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hawk.prove import contract

# baseline = the event format as it was first agreed. current = the format today.
HERE = Path(__file__).parent
BASELINE = HERE / "schema_baseline"
CURRENT = contract.SCHEMAS
NAMES = sorted(p.name for p in BASELINE.glob("*.json"))


# Reads one schema file.
def load(folder: Path, name: str) -> dict:
    return json.loads((folder / name).read_text(encoding="utf-8"))


# A new contract file without a baseline would not be protected at all.
def test_there_is_a_baseline_for_every_contract():
    assert NAMES and NAMES == sorted(p.name for p in CURRENT.glob("*.json"))


@pytest.mark.parametrize("name", NAMES)
# Old readers must survive: no old field may disappear or change its meaning.
def test_old_fields_unchanged_and_nothing_removed(name):
    old, new = load(BASELINE, name)["properties"], load(CURRENT, name)["properties"]
    for field, rule in old.items():
        assert field in new, f"{name}: field {field} was removed (needs a v2 contract)"
        strip = lambda r: {k: v for k, v in r.items() if k != "description"}  # noqa: E731 - wording may change.
        assert strip(new[field]) == strip(rule), f"{name}: the rule for {field} changed (needs a v2 contract)"


@pytest.mark.parametrize("name", NAMES)
# Making a field required (or no longer required) would also break someone.
def test_required_list_unchanged(name):
    assert load(CURRENT, name)["required"] == load(BASELINE, name)["required"]


@pytest.mark.parametrize("name", NAMES)
# New fields are allowed only if they are optional.
def test_new_fields_are_optional_and_checkable(name):
    old, new = load(BASELINE, name), load(CURRENT, name)
    added = set(new["properties"]) - set(old["properties"])
    for field in added:
        assert field not in new["required"], f"{name}: new field {field} must be optional"
        assert set(new["properties"][field]) <= contract.SUPPORTED, f"{name}: {field} uses a rule nobody checks"


# The strongest check: every event that was good before must still be good now.
def test_every_old_good_event_is_still_good():
    cases = json.loads((HERE / "contract_cases.json").read_text(encoding="utf-8"))["cases"]
    new_fields = set()
    for name in NAMES:
        new_fields |= set(load(CURRENT, name)["properties"]) - set(load(BASELINE, name)["properties"])
    # Leave out examples that use the new fields on purpose.
    old_good = [c for c in cases if c["expect"] is None and not any(f'"{f}"' in (c["value"] or "") for f in new_fields)]
    assert len(old_good) >= 5  # The good v1 events from Phase 7.
    for c in old_good:
        assert contract.reject_reason(c["topic"], c["value"].encode("utf-8")) is None, c["name"]
