// sim.test.ts - the browser bank must keep its promises, whatever the visitor breaks.   Run: npm test
import assert from "node:assert/strict";
import { test } from "node:test";
import type { Plan } from "./feed.ts";
import { SimBank } from "./sim.ts";

const go = (b: SimBank, seconds: number) => { for (let i = 0; i < seconds * 10; i++) b.tick(0.1); };
const settle = (b: SimBank) => { b.traffic = false; for (let i = 0; i < 600 && !b.settled; i++) b.tick(0.1); };
const failed = (b: SimBank) => b.proof!.checks.filter((c) => c.status !== "PASS").map((c) => c.title);

const EVERYTHING: Plan = { rate: 8, steps: [
  { do: "attack", victims: 12, rupees: 6000 }, { do: "kill-ledger", seconds: 7 }, { do: "kill-worker", seconds: 5 },
  { do: "bad-network", payments: 40, mode: "CHAOS" }, { do: "same-100", copies: 200, rupees: 42 }, { do: "pay", to: "bank", rupees: 900 }] };

test("everything broken at once, 40 different banks: every paisa is still right", () => {
  const seen = new Set<string>();
  for (let seed = 1; seed <= 40; seed++) {
    const b = new SimBank(seed, 1000);
    go(b, 5);
    assert.equal(b.run(EVERYTHING), null);
    assert.equal(b.run(EVERYTHING), "another simulation is still running");
    go(b, 45);
    settle(b);
    b.prove();
    assert.deepEqual(failed(b), [], `seed ${seed}`);
    assert.equal(b.repeats, 199, "199 of 200 copies refused");
    for (const p of b.payments.values()) seen.add(p.state);
  }
  assert.deepEqual([...seen].sort(), ["FAILED", "POSTED", "REVERSED"]); // The chaos really happened.
});

test("the ring is stopped while security is open, and honest people are left alone", () => {
  for (let seed = 1; seed <= 40; seed++) {
    const b = new SimBank(seed, 1000);
    b.rate = 6;
    go(b, 60);
    assert.deepEqual(b.alerts, [], `seed ${seed}: an honest customer was stopped`);
    b.run({ rate: 2, steps: [{ do: "attack", victims: 11, rupees: 6000 }] });
    go(b, 25);
    assert.ok(b.blocked.has("m1"), `seed ${seed}: mule 1 got away`);
    assert.ok(![...b.payments.values()].some((p) => p.src === "m1" && p.state !== "FAILED"));
  }
});

test("settlement finds exactly the planted mistakes", () => {
  const b = new SimBank(7, 1000);
  b.rate = 8;
  go(b, 30);
  settle(b);
  b.run({ rate: 0.5, steps: [{ do: "settle", drop: 2, amount: 3, duplicate: 1, unknown: 2 }] });
  go(b, 2);
  assert.deepEqual(Object.fromEntries(b.breaks.map((x) => [x.type, x.n])), { AMOUNT_MISMATCH: 3, DUPLICATE: 1, UNKNOWN_SETTLEMENT: 2, MISSING_IN_SETTLEMENT: 2 });
});

test("the check can fail: one paisa too many is noticed", () => {
  const b = new SimBank(3, 1000);
  go(b, 10);
  settle(b);
  b.entries[b.entries.length - 1]!.paise += 1;
  b.prove();
  assert.equal(b.proof!.passed, false);
  assert.ok(failed(b).includes("All debits equal all credits, to the paisa"));
});

test("frames and traces show whole payments", () => {
  const b = new SimBank(5, 1000);
  go(b, 20);
  settle(b);
  const f = b.frame(), p = f.latest.find((x) => x.type === "OUTWARD") ?? f.latest[0]!;
  assert.equal(f.books.debits, f.books.credits);
  assert.ok(b.trace(p.id).entries.length >= 2 && b.trace(p.id).states.length >= 1);
});
