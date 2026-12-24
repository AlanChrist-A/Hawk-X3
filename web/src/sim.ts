// sim.ts - a small bank that runs inside the visitor's browser, for the public site.
//
// CAREFUL: this is a MODEL. The real bank is Java, Postgres and Kafka on the owner's laptop. The page always says which one you see.
// It keeps the same promises with the same ideas:
//   1. Every payment writes two equal sides (debit and credit), in whole paise.
//   2. A repeated request carries the same key, so it can never pay twice.
//   3. Money sent to another bank waits as PENDING until the network answers. No answer -> ask -> post or give back.
//   4. A caught account may receive but not send.
// It hands out the same Frame as the live bank, so the page does not care where frames come from.
// No imports that need a browser: sim.test.ts runs this file directly in Node.
import type { Check, Entry, Frame, Payment, Plan, Trace } from "./feed";

const PEOPLE = 40, SHOPS = 5, RING = 3;
const OPENING = 500_000_00; // Rs 5 lakh each, in paise. Same as the live bank.
const CLEARING = "clearing"; // The bank's own account for money that is on its way to or from other banks.
const FUNDING = "funding"; // Where the opening deposits came from.
const RECOVERY_S = 6; // CHANGE ME: how long a silent payment waits before the bank asks the network what happened.

export interface SimEntry { payment: string; account: string; side: "D" | "C"; paise: number; balance: number; at: number }
interface Request { key: string; type: Payment["type"]; src: string | null; dst: string | null; paise: number; honest: boolean }
interface Wait { payment: Payment; due: number; ask: boolean } // ask: the network was silent, so the bank must ask first.
interface Later { due: number; go: () => void }

export class SimBank {
  now: number; // Seconds, like the live frames.
  names: Record<string, string> = {};
  balance = new Map<string, number>();
  entries: SimEntry[] = [];
  payments = new Map<string, Payment>();
  keys = new Map<string, string>(); // Request key -> payment id. This map is why a retry cannot pay twice.
  network = new Map<string, "SUCCESS" | "FAILED" | "VOIDED">(); // What the other banks' network knows about each payment.
  states = new Map<string, { state: string; reason: string; at: number }[]>();
  waiting: Request[] = []; // Clients that got no answer because the ledger is down. They retry with the same key.
  blocked = new Set<string>();
  alerts: Frame["alerts"] = [];
  events: Frame["events"] = [];
  breaks: Frame["breaks"] = [];
  proof: Frame["proof"] = null;
  traffic = true;
  rate = 2;
  ledgerUp = true;
  workerUp = true;
  running = false;
  repeats = 0; // Copies refused because their key was already used.
  private unseen: Payment[] = []; // Posted payments the risk desk has not looked at yet.
  private scored = 0;
  private pending: Wait[] = [];
  private later: Later[] = [];
  private trouble = { mode: "CHAOS", left: 0 };
  private nextHonest = 0;
  private serial = 0;
  private random: () => number;

  constructor(seed = Date.now(), now = Date.now() / 1000) {
    this.now = now;
    // mulberry32: a tiny seeded random generator, so the test can replay exactly the same bank.
    let a = seed >>> 0;
    this.random = () => { a = (a + 0x6d2b79f5) >>> 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
    this.balance.set(CLEARING, 0);
    this.balance.set(FUNDING, 0);
    const open = (id: string, name: string, paise: number) => {
      this.names[id] = name;
      this.balance.set(id, 0);
      if (paise) this.write("opening", FUNDING, id, paise);
    };
    for (let i = 1; i <= PEOPLE; i++) open(`c${i}`, `Customer ${i}`, OPENING);
    for (let i = 1; i <= SHOPS; i++) open(`s${i}`, `Shop ${i}`, OPENING);
    for (let i = 1; i <= RING; i++) open(`m${i}`, `Mule ${i}`, 0);
    this.say("The bank is open: 40 customers, 5 shops");
  }

  say(text: string, kind: "info" | "good" | "bad" = "info") {
    this.events.push({ at: this.now, text, kind });
    if (this.events.length > 40) this.events.shift();
  }

  // ---- The books. This is the only place where money changes hands.
  private write(payment: string, from: string, to: string, paise: number) {
    for (const [account, side, change] of [[from, "D", -paise], [to, "C", paise]] as const) {
      const balance = (this.balance.get(account) ?? 0) + change;
      this.balance.set(account, balance);
      this.entries.push({ payment, account, side, paise, balance, at: this.now });
    }
  }

  private move(p: Payment, state: Payment["state"], reason: string) {
    p.state = state;
    p.changed = this.now;
    this.states.get(p.id)!.push({ state, reason, at: this.now });
    if (state === "POSTED") this.unseen.push(p);
  }

  /** One request reaches the ledger. Returns the payment, or null when the ledger is down. */
  private request(r: Request): Payment | null {
    if (!this.ledgerUp) { this.waiting.push(r); return null; }
    const known = this.keys.get(r.key);
    if (known) { this.repeats++; return this.payments.get(known)!; } // Seen before: same answer, no money moves.
    const p: Payment = { id: `p${++this.serial}`, type: r.type, src: r.src, dst: r.dst, paise: r.paise, state: "PENDING", why: null, at: this.now, changed: this.now };
    this.payments.set(p.id, p);
    this.keys.set(r.key, p.id);
    this.states.set(p.id, []);
    const refuse = r.src && this.blocked.has(r.src) ? "ACCOUNT_BLOCKED" : r.src && this.balance.get(r.src)! < r.paise ? "INSUFFICIENT_FUNDS" : null;
    if (refuse) { p.why = refuse; this.move(p, "FAILED", refuse); return p; }
    if (r.type === "ON_US") { this.write(p.id, r.src!, r.dst!, r.paise); this.move(p, "POSTED", "both sides written"); }
    else if (r.type === "INWARD") { this.network.set(p.id, "SUCCESS"); this.write(p.id, CLEARING, r.dst!, r.paise); this.move(p, "POSTED", "both sides written"); }
    else {
      this.write(p.id, r.src!, CLEARING, r.paise);
      this.move(p, "PENDING", "debited, sent to the other bank");
      this.send(p);
    }
    return p;
  }

  private send(p: Payment) {
    let mode = "NONE";
    if (this.trouble.left > 0) {
      this.trouble.left--;
      mode = this.trouble.mode === "CHAOS" ? this.pick(["DROP", "LATE", "DECLINE", "ACCEPT_THEN_TIMEOUT"]) : this.trouble.mode;
    }
    if (mode === "NONE" || mode === "ACCEPT_THEN_TIMEOUT") this.network.set(p.id, "SUCCESS");
    if (mode === "DECLINE") this.network.set(p.id, "FAILED");
    const silent = mode === "DROP" || mode === "LATE" || mode === "ACCEPT_THEN_TIMEOUT";
    if (mode === "LATE") this.later.push({ due: this.now + RECOVERY_S + (this.random() - 0.5) * 6, go: () => { if (!this.network.has(p.id)) this.network.set(p.id, "SUCCESS"); } });
    this.pending.push({ payment: p, ask: silent, due: this.now + (silent ? RECOVERY_S : 1.6 + this.random()) });
  }

  private answer(w: Wait) {
    const p = w.payment;
    if (!this.network.has(p.id)) this.network.set(p.id, "VOIDED"); // Never arrived: block it for ever, so a late copy cannot land after the refund.
    if (this.network.get(p.id) === "SUCCESS") return this.move(p, "POSTED", w.ask ? "no reply, asked the network: it had arrived" : "the other bank confirmed");
    this.write(p.id, CLEARING, p.src!, p.paise); // Give the money back.
    p.why = this.network.get(p.id) === "VOIDED" ? "NEVER_ARRIVED" : "OTHER_BANK_REFUSED";
    this.move(p, "REVERSED", p.why === "NEVER_ARRIVED" ? "never arrived: cancelled and money returned" : "the other bank refused: money returned");
  }

  // ---- The risk desk. shortcut: three plain rules instead of the real LightGBM model; the page says so.
  private score() {
    const batch = this.unseen;
    this.unseen = [];
    for (const p of batch) {
      this.scored++;
      if (!p.dst || !p.dst.startsWith("m") && !p.dst.startsWith("c") || this.alerts.some((a) => a.account === p.dst)) continue;
      const incoming = [...this.payments.values()].filter((q) => q.dst === p.dst && q.state === "POSTED" && q.at > this.now - 90);
      const payers = new Set(incoming.map((q) => q.src ?? q.id)).size;
      const total = incoming.reduce((s, q) => s + q.paise, 0);
      const passedOn = incoming.some((q) => q.src && this.alerts.some((a) => a.account === q.src));
      const before = this.balance.get(p.dst)! - total; // What the account held before this burst.
      if (!passedOn && !(payers >= 4 && total > 3 * Math.max(before, 0))) continue;
      this.alerts.unshift({
        account: p.dst, score: 1, at: this.now, seconds_to_detect: this.now - p.at, blocked: true, cleared: false,
        reasons: passedOn ? ["received money from an account that was already stopped"]
          : [`${payers} different payers in 90 seconds`, `Rs ${Math.round(total / 100).toLocaleString("en-IN")} arrived in an almost empty account`],
      });
      this.blocked.add(p.dst);
      this.say(`${this.names[p.dst]} stopped at security`, "good");
    }
  }

  // ---- What the visitor can do.
  run(plan: Plan): string | null {
    if (this.running) return "another simulation is still running";
    this.running = true;
    this.rate = plan.rate;
    this.traffic = true;
    let t = this.now + 0.3, end = t;
    const at = (due: number, go: () => void) => { this.later.push({ due, go }); end = Math.max(end, due); };
    // Failures start first and everything else follows at once, so a crash can hit an attack. (The real bank runs steps one after another.)
    const order = [...plan.steps].sort((a, b) => Number(!a.do.startsWith("kill")) - Number(!b.do.startsWith("kill")));
    for (const s of order) {
      if (s.do === "kill-ledger") {
        at(t, () => { this.ledgerUp = false; this.say("Ledger closed in the middle of traffic", "bad"); });
        at(t + s.seconds, () => { this.ledgerUp = true; const n = this.waiting.length; this.say(`Ledger is open again. ${n} waiting payment${n === 1 ? "" : "s"} retried with the same pass`, "good"); });
      } else if (s.do === "kill-worker") {
        at(t, () => { this.workerUp = false; this.say("Security desk closed. Payments must continue", "bad"); });
        at(t + s.seconds, () => { this.workerUp = true; this.say(`Security is back and checks ${this.unseen.length} missed payments`, "good"); });
      } else if (s.do === "bad-network") {
        at(t, () => { this.trouble = { mode: s.mode, left: s.payments }; this.say(`Trouble at the other banks for the next ${s.payments} payments`, "bad"); });
        // Make sure there is something to go wrong.
        for (let i = 0; i < Math.min(s.payments, 12); i++) at(t + 0.4 + i * 0.35, () => this.pay(this.person(), null, 300_00 + this.random() * 4000_00));
      } else if (s.do === "same-100") {
        at(t, () => {
          const [src, dst] = [this.person(), "s1"], key = `same-${this.now}`;
          for (let i = 0; i < s.copies; i++) this.request({ key, type: "ON_US", src, dst, paise: Math.round(s.rupees * 100), honest: true });
          const done = () => { const made = this.keys.has(key) ? 1 : 0; this.say(`The same payment sent ${s.copies} times: ${made} payment made`, made === 1 ? "good" : "bad"); };
          if (this.ledgerUp) done(); else this.whenOpen(done);
        });
      } else if (s.do === "pay") {
        at(t, () => {
          const p = this.pay("c1", s.to === "customer" ? "c2" : s.to === "shop" ? "s1" : null, Math.round(s.rupees * 100));
          this.say(p ? `Your payment of Rs ${s.rupees.toLocaleString("en-IN")} left Customer 1` : "Your payment is waiting: the ledger is closed", p ? "good" : "info");
        });
      } else if (s.do === "attack") {
        at(t, () => this.say("Fraud ring: victims start paying Mule 1", "bad"));
        let stolen = 0;
        for (let i = 0; i < s.victims; i++) {
          const paise = Math.round(s.rupees * 100 * (0.5 + this.random()));
          stolen += paise;
          at(t + 0.3 + i * 0.45, () => this.pay(i % 11 < 7 ? this.person() : null, "m1", paise));
        }
        let start = t + s.victims * 0.45 + 2, carried = Math.round(stolen * 0.9);
        for (const [src, dst] of [["m1", "m2"], ["m2", "m3"], ["m3", null]] as const) {
          const paise = carried;
          at(start, () => {
            const p = this.pay(src, dst, paise);
            if (p) this.say(`${this.names[src]} sends Rs ${Math.round(paise / 100).toLocaleString("en-IN")} to ${dst ? this.names[dst] : "another bank"}: ${p.state === "FAILED" ? "STOPPED" : "got through"}`, p.state === "FAILED" ? "good" : "bad");
          });
          carried = Math.round(carried * 0.95);
          start += 1.6;
        }
      } else if (s.do === "settle") {
        at(t, () => {
          const kinds = [["drop", "MISSING_IN_SETTLEMENT"], ["amount", "AMOUNT_MISMATCH"], ["duplicate", "DUPLICATE"], ["unknown", "UNKNOWN_SETTLEMENT"]] as const;
          this.settle(Object.fromEntries(kinds.map(([k, type]) => [type, s[k]])));
        });
      }
    }
    this.later.push({ due: end + 0.5, go: () => { this.running = false; this.say("Your simulation has finished", "good"); } });
    return null;
  }

  private settle(planted: Record<string, number>) {
    // The network's file for the day, with the visitor's mistakes put in. Then every line is compared with our own books.
    const sent = [...this.payments.values()].filter((p) => p.type !== "ON_US" && p.state === "POSTED");
    const file = sent.map((p) => ({ id: p.id, paise: p.paise }));
    const take = (n: number) => file.splice(0, n);
    const wrong = take(planted.AMOUNT_MISMATCH ?? 0).map((l) => ({ ...l, paise: l.paise + 100 }));
    const twice = take(planted.DUPLICATE ?? 0);
    take(planted.MISSING_IN_SETTLEMENT ?? 0); // Left out of the file.
    file.push(...wrong, ...twice, ...twice, ...Array.from({ length: planted.UNKNOWN_SETTLEMENT ?? 0 }, (_, i) => ({ id: `nobody-${i}`, paise: 100_00 })));

    const found: Record<string, number> = {}, seen = new Set<string>();
    const add = (type: string) => { found[type] = (found[type] ?? 0) + 1; };
    for (const line of file) {
      const ours = this.payments.get(line.id);
      if (!ours) add("UNKNOWN_SETTLEMENT");
      else if (seen.has(line.id)) add("DUPLICATE");
      else if (ours.paise !== line.paise) add("AMOUNT_MISMATCH");
      seen.add(line.id);
    }
    for (const p of sent) if (!seen.has(p.id)) add("MISSING_IN_SETTLEMENT");
    this.breaks = Object.entries(found).map(([type, n]) => ({ type, state: "OPEN", n, oldest_s: 0 }));
    const total = Object.values(found).reduce((a, b) => a + b, 0);
    this.say(`The day's file was compared line by line: ${total} mistake${total === 1 ? "" : "s"} found`, "info");
  }

  clear(account: string) {
    this.blocked.delete(account);
    for (const a of this.alerts) if (a.account === account) { a.cleared = true; a.blocked = false; }
    this.say(`${this.names[account]} cleared by a person and let through`, "good");
  }

  /** Real checks on this model's own books. The real bank runs 22; these are the ones a browser can do. */
  prove(): void {
    const sum = (list: SimEntry[], side: "D" | "C") => list.reduce((s, e) => s + (e.side === side ? e.paise : 0), 0);
    const by = new Map<string, SimEntry[]>(), balances = new Map<string, number>();
    for (const e of this.entries) {
      by.set(e.payment, [...(by.get(e.payment) ?? []), e]);
      balances.set(e.account, (balances.get(e.account) ?? 0) + (e.side === "C" ? e.paise : -e.paise));
    }
    const all = [...this.payments.values()];
    const legs = (p: Payment) => (by.get(p.id) ?? []).length;
    const checks: [string, boolean][] = [
      ["All debits equal all credits, to the paisa", sum(this.entries, "D") === sum(this.entries, "C")],
      ["Both sides of every single payment are equal", [...by.values()].every((l) => sum(l, "D") === sum(l, "C"))],
      ["Every balance equals the sum of its entries", [...this.balance].every(([a, b]) => (balances.get(a) ?? 0) === b)],
      ["No customer went below zero", Object.keys(this.names).every((a) => this.balance.get(a)! >= 0)],
      ["Every request made exactly one payment", new Set(this.keys.values()).size === this.payments.size && this.keys.size === this.payments.size],
      ["Refused payments moved no money", all.every((p) => p.state !== "FAILED" || legs(p) === 0)],
      ["Returned payments gave back exactly what they took", all.every((p) => p.state !== "REVERSED" || legs(p) === 4)],
      ["The books and the other banks agree on every payment", all.every((p) => p.type === "ON_US" || p.state === "FAILED" || p.state === "PENDING" || (this.network.get(p.id) === "SUCCESS") === (p.state === "POSTED"))],
      ["No payment is still waiting", !all.some((p) => p.state === "PENDING") && this.waiting.length === 0],
      ["Stopped accounts sent nothing after they were stopped", this.alerts.every((a) => !a.blocked || !all.some((p) => p.src === a.account && p.at > a.at && p.state !== "FAILED"))],
    ];
    const list: Check[] = checks.map(([title, ok], i) => ({ id: `B${i + 1}`, title, status: ok ? "PASS" : "FAIL" }));
    this.proof = { at: this.now, passed: list.every((c) => c.status === "PASS"), error: null, checks: list };
    this.say(`Final check: ${list.filter((c) => c.status === "PASS").length} of ${list.length} passed`, this.proof.passed ? "good" : "bad");
  }

  get settled() { return this.ledgerUp && !this.pending.length && !this.waiting.length; }

  // ---- Time.
  private waitingForOpen: (() => void)[] = [];
  private whenOpen(go: () => void) { this.waitingForOpen.push(go); }
  private pick<T>(list: T[]): T { return list[Math.floor(this.random() * list.length)]!; }
  private person() { return `c${1 + Math.floor(this.random() * PEOPLE)}`; }
  private pay(src: string | null, dst: string | null, paise: number) {
    return this.request({ key: `k${this.now}-${this.random()}`, type: !src ? "INWARD" : dst ? "ON_US" : "OUTWARD", src, dst, paise: Math.max(100, Math.round(paise)), honest: true });
  }

  /** Moves the bank forward by `seconds`. */
  tick(seconds: number) {
    this.now += seconds;
    const due = this.later.filter((l) => l.due <= this.now).sort((a, b) => a.due - b.due);
    this.later = this.later.filter((l) => l.due > this.now);
    for (const l of due) l.go();
    if (this.ledgerUp) {
      const retry = this.waiting;
      this.waiting = [];
      for (const r of retry) this.request(r);
      for (const go of this.waitingForOpen.splice(0)) go();
      for (const w of this.pending.filter((w) => w.due <= this.now)) this.answer(w);
      this.pending = this.pending.filter((w) => w.due > this.now);
    }
    if (this.traffic && this.now >= this.nextHonest) {
      this.nextHonest = this.now - Math.log(1 - this.random()) / this.rate;
      const r = this.random(), src = this.person(), size = Math.exp(5.2 + (this.random() + this.random() - 1) * 1.8) * 100;
      if (r < 0.5) this.pay(src, `s${1 + Math.floor(this.random() * SHOPS)}`, size);
      else if (r < 0.7) { const dst = this.person(); if (dst !== src) this.pay(src, dst, size * 2); }
      else if (r < 0.88) this.pay(src, null, size * 3);
      else this.pay(null, src, size * 4);
    }
    if (this.workerUp && this.unseen.length) this.score();
  }

  // shortcut: re-reads every payment for each frame. Fine for hours of play; keep running totals if it must run for days.
  frame(): Frame {
    const all = [...this.payments.values()];
    const group = <K extends "state" | "type">(key: K, list: Payment[]) => {
      const m = new Map<string, { n: number; paise: number }>();
      for (const p of list) { const g = m.get(p[key]) ?? { n: 0, paise: 0 }; g.n++; g.paise += p.paise; m.set(p[key], g); }
      return [...m].map(([k, v]) => ({ [key]: k, ...v })) as unknown as ({ [P in K]: string } & { n: number; paise: number })[];
    };
    const caught = new Set(this.alerts.map((a) => a.account)), trail = new Map<string, Frame["trail"][number]>();
    for (const p of all) {
      if (p.state !== "POSTED" || p.paise < 1000_00 || !(caught.has(p.src ?? "") || caught.has(p.dst ?? ""))) continue;
      const src = p.src ?? "outside", dst = p.dst ?? "outside", t = trail.get(src + dst) ?? { src, dst, paise: 0, n: 0 };
      t.paise += p.paise; t.n++;
      trail.set(src + dst, t);
    }
    return {
      at: this.now, states: group("state", all), minute: group("type", all.filter((p) => p.state === "POSTED" && p.at > this.now - 60)),
      latest: [...all].sort((a, b) => b.changed - a.changed).slice(0, 14).map((p) => ({ ...p })),
      books: { debits: this.entries.reduce((s, e) => s + (e.side === "D" ? e.paise : 0), 0), credits: this.entries.reduce((s, e) => s + (e.side === "C" ? e.paise : 0), 0) },
      cdc: null, worker: { scored: this.scored, behind: this.unseen.length, alive: this.workerUp }, breaks: this.breaks,
      alerts: this.alerts.map((a) => ({ ...a })), trail: [...trail.values()], names: this.names, p50_ms: null, p99_ms: null,
      events: [...this.events], proof: this.proof, traffic: this.traffic, rate: this.rate, ledger_up: this.ledgerUp, waiting: this.waiting.length, repeats: this.repeats, running: this.running,
    };
  }

  trace(id: string): Trace {
    const label = (a: string) => (a === CLEARING ? "Money on its way (other banks)" : this.names[a] ?? a);
    const entries: Entry[] = this.entries.filter((e) => e.payment === id).map((e) => ({ name: label(e.account), kind: e.account === CLEARING ? "SYSTEM" : "CUSTOMER", side: e.side, paise: e.paise, balance: e.account === CLEARING ? null : e.balance, at: e.at }));
    return { states: this.states.get(id) ?? [], entries };
  }
}
