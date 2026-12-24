"""Turns the last drill (data/live/recording.jsonl) into the demo's web/public/recording.json.
Run from the project folder, after `hawk live --drill`:  uv run python web/make_recording.py

The proof takes minutes in which nothing on the page changes, so only a few of those frames are kept.
The clock on the page jumps there; every number shown is still a real recorded frame.
"""
import json
from pathlib import Path

# One line per picture of the bank.
frames = [json.loads(line) for line in Path("data/live/recording.jsonl").read_text(encoding="utf-8").splitlines()]
# kept = what we keep, waiting = counts the pictures in between.
kept, waiting = [], 0
for f in frames:
    waiting = 0 if f["traffic"] else waiting + 1  # Traffic is paused only while the settlement file and the proof run.
    if waiting <= 8 or waiting % 60 == 0:  # CHANGE ME: how much of the wait the viewer sees.
        kept.append(f)
# Never publish a run that did not end well.
assert kept[-1]["proof"] and kept[-1]["proof"]["passed"], "this drill did not end with a passed proof; do not publish it"
# Save it without spaces, so the page loads fast.
out = Path("web/public/recording.json")
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(kept, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
print(f"{len(frames)} frames -> {len(kept)}, {out.stat().st_size // 1024} KB")
