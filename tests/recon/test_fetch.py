"""test_fetch.py - `hawk recon fetch` must never write outside its inbox, whatever the switch says.

What it proves: a file name from the switch like "../../evil.csv" is refused before anything is
  written, and a real name ("HAWK_SETTLE_0001.csv") still downloads.
Run: uv run pytest tests/recon -q   (no Docker needed: the switch is faked)
"""

import pytest

from hawk.recon import __main__ as cli


class FakeResponse:  # Just enough of an httpx response for fetch().
    # A fake web answer.
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        return self

    def json(self):
        return self.body

    @property
    def content(self):
        return b"file bytes"


# A fake switch that offers one file with the given name.
def fake_switch(monkeypatch, tmp_path, file_name):
    """Points the folders at tmp_path and makes the switch list one file called file_name."""
    monkeypatch.setattr(cli, "INBOX", tmp_path / "inbox")
    monkeypatch.setattr(cli, "ARCHIVE", tmp_path / "archive")
    monkeypatch.setattr(cli, "REJECTED", tmp_path / "rejected")
    listing = [{"file_name": file_name, "cycle": 1}]
    monkeypatch.setattr(cli.httpx, "get",
                        lambda url, **_: FakeResponse(listing if url.endswith("/files") else None))


@pytest.mark.parametrize("bad", ["../../evil.csv", "..\\evil.csv", "C:/Windows/evil.csv", "HAWK_SETTLE_0001.csv.exe"])
# A name like ../../x would write outside our folder (path traversal). It must be refused.
def test_unsafe_names_are_refused_and_nothing_is_written(monkeypatch, tmp_path, bad):
    fake_switch(monkeypatch, tmp_path, bad)
    with pytest.raises(ValueError, match="unsafe settlement file name"):
        cli.fetch()
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == []  # Not one byte anywhere.


# A normal name still works.
def test_a_real_name_still_downloads(monkeypatch, tmp_path):
    fake_switch(monkeypatch, tmp_path, "HAWK_SETTLE_0001.csv")
    assert cli.fetch() == ["HAWK_SETTLE_0001.csv"]
    assert (tmp_path / "inbox" / "HAWK_SETTLE_0001.csv").read_bytes() == b"file bytes"
