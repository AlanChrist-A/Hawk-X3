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

// How many of each there are. RING = the mules of the fraud ring. CHANGE ME: more people = busier books, not faster traffic.
const PEOPLE = 40,
  SHOPS = 5,
  RING = 3;
const OPENING = 500_000_00; // Rs 5 lakh each, in paise. Same as the live bank.
const CLEARING = "clearing"; // The bank's own account for money that is on its way to or from other banks.
const FUNDING = "funding"; // Where the opening deposits came from.
const RECOVERY_S = 6; // CHANGE ME: how long a silent payment waits before the bank asks the network what happened.

// One line in the books. "D" = debit (money out of a customer's account), "C" = credit (money in).
export interface SimEntry {
  payment: string;
  account: string;
  side: "D" | "C";
  paise: number;
  balance: number;
  at: number;
}
// What a phone sends to the bank. src or dst is null when that person is at another bank.
interface Request {
  key: string;
  type: Payment["type"];
  src: string | null;
  dst: string | null;
  paise: number;
  honest: boolean;
}
// A payment that waits for the other bank's answer, and when that answer is due.
interface Wait {
  payment: Payment;
  due: number;
  ask: boolean;
} // ask: the network was silent, so the bank must ask first.
// Something planned for later: when, and what to do then.
interface Later {
  due: number;
  go: () => void;
}

// One object of this class = one whole bank with its customers, books and clock.
export class SimBank {
  now: number; // Seconds, like the live frames.
  // Account id -> name to show, for example "c18" -> "Customer 18".
  names: Record<string, string> = {};
  // Account id -> money in paise. Whole numbers only: decimals would lose tiny amounts.
  balance = new Map<string, number>();
  // The books. Lines are only ever added, never changed or removed.
  entries: SimEntry[] = [];
  // Payment id -> payment.
  payments = new Map<string, Payment>();
  keys = new Map<string, string>(); // Request key -> payment id. This map is why a retry cannot pay twice.
  network = new Map<string, "SUCCESS" | "FAILED" | "VOIDED">(); // What the other banks' network knows about each payment.
  // Payment id -> its history: every state it went through, and why.
  states = new Map<string, { state: string; reason: string; at: number }[]>();
  waiting: Request[] = []; // Clients that got no answer because the ledger is down. They retry with the same key.
  // Accounts the risk desk stopped. They can receive, not send.
  blocked = new Set<string>();
  // What the risk desk found. Newest first.
  alerts: Frame["alerts"] = [];
  // The news lines under the airfield.
  events: Frame["events"] = [];
  // Mistakes found in the day's file.
  breaks: Frame["breaks"] = [];
  // The result of the last "Prove every paisa", or null before the first one.
  proof: Frame["proof"] = null;
  // true = honest customers keep paying by themselves.
  traffic = true;
  // How many honest payments per second, on average.
  rate = 2;
  // false = the ledger has "crashed".
  ledgerUp = true;
  // false = the risk desk is closed.
  workerUp = true;
  // true = the visitor's simulation is still going on.
  running = false;
  repeats = 0; // Copies refused because their key was already used.
  private unseen: Payment[] = []; // Posted payments the risk desk has not looked at yet.
  // How many payments the risk desk has checked so far.
  private scored = 0;
  // Payments whose answer from the other bank is still to come.
  private pending: Wait[] = [];
  // Steps of the simulation that start later.
  private later: Later[] = [];
  // How many of the next outgoing payments go wrong, and in which way.
  private trouble = { mode: "CHAOS", left: 0 };
  // When the next honest payment is due.
  private nextHonest = 0;
  // A counter for payment ids: p1, p2, p3...
  private serial = 0;
  // Our own dice. Math.random cannot be replayed; this one can.
  private random: () => number;

  // A new bank. The same seed always gives the same bank, which is what the tests need.
  constructor(seed = Date.now(), now = Date.now() / 1000) {
    this.now = now;
    // mulberry32: a tiny seeded random generator, so the test can replay exactly the same bank.
    // >>> 0 turns the seed into a whole number between 0 and 4,294,967,295.
    let a = seed >>> 0;
    this.random = () => {
      // Each call moves the hidden number on by a fixed step...
      a = (a + 0x6d2b79f5) >>> 0;
      // ...and mixes its bits, so the result looks random.
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      // Divide by 2^32 to get a number from 0 up to (not including) 1.
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
    // The bank's two own accounts start at zero.
    this.balance.set(CLEARING, 0);
    this.balance.set(FUNDING, 0);
    // Opens one account: a name, a zero balance, then the first deposit.
    const open = (id: string, name: string, paise: number) => {
      this.names[id] = name;
      this.balance.set(id, 0);
      // The deposit is a normal double entry, so even the first rupee comes from somewhere.
      if (paise) this.write("opening", FUNDING, id, paise);
    };
    // 40 customers, 5 shops, and 3 mules who start with nothing.
    for (let i = 1; i <= PEOPLE; i++) open(`c${i}`, `Customer ${i}`, OPENING);
    for (let i = 1; i <= SHOPS; i++) open(`s${i}`, `Shop ${i}`, OPENING);
    for (let i = 1; i <= RING; i++) open(`m${i}`, `Mule ${i}`, 0);
    // The first news line.
    this.say("The bank is open: 40 customers, 5 shops");
  }

  // Adds a news line. The page colours it by kind.
  say(text: string, kind: "info" | "good" | "bad" = "info") {
    this.events.push({ at: this.now, text, kind });
    // Keep only the last 40, so memory does not grow for ever.
    if (this.events.length > 40) this.events.shift();
  }

  // ---- The books. This is the only place where money changes hands.
  private write(payment: string, from: string, to: string, paise: number) {
    // Exactly two lines with the same amount. That is double entry.
    for (const [account, side, change] of [
      [from, "D", -paise],
      [to, "C", paise],
    ] as const) {
      // The new balance of this account.
      const balance = (this.balance.get(account) ?? 0) + change;
      this.balance.set(account, balance);
      // Store the line together with the balance after it, like a bank statement.
      this.entries.push({ payment, account, side, paise, balance, at: this.now });
    }
  }

  // Gives a payment a new state and writes it into its history.
  private move(p: Payment, state: Payment["state"], reason: string) {
    p.state = state;
    p.changed = this.now;
    this.states.get(p.id)!.push({ state, reason, at: this.now });
    // Money has landed, so the risk desk should look at it.
    if (state === "POSTED") this.unseen.push(p);
  }

  /** One request reaches the ledger. Returns the payment, or null when the ledger is down. */
  private request(r: Request): Payment | null {
    // Nobody answers. The phone keeps the request, with its key, and tries again later.
    if (!this.ledgerUp) {
      this.waiting.push(r);
      return null;
    }
    // Has this key been used before?
    const known = this.keys.get(r.key);
    // CAREFUL: this check comes before any money moves. It is the whole idea of idempotency.
    if (known) {
      this.repeats++;
      return this.payments.get(known)!;
    } // Seen before: same answer, no money moves.
    // A new payment. Its result is not known yet.
    const p: Payment = {
      id: `p${++this.serial}`,
      type: r.type,
      src: r.src,
      dst: r.dst,
      paise: r.paise,
      state: "PENDING",
      why: null,
      at: this.now,
      changed: this.now,
    };
    // Save the payment and the key together. In the real bank one database transaction does this.
    this.payments.set(p.id, p);
    this.keys.set(r.key, p.id);
    this.states.set(p.id, []);
    // Is there a reason to say no? The first match wins; null means everything is fine.
    const refuse =
      r.src && this.blocked.has(r.src)
        ? "ACCOUNT_BLOCKED"
        : r.src && this.balance.get(r.src)! < r.paise
          ? "INSUFFICIENT_FUNDS"
          : null;
    // Refused: the payment is saved as FAILED and no money moves.
    if (refuse) {
      p.why = refuse;
      this.move(p, "FAILED", refuse);
      return p;
    }
    // Both people are in this bank: finished in one step.
    if (r.type === "ON_US") {
      this.write(p.id, r.src!, r.dst!, r.paise);
      this.move(p, "POSTED", "both sides written");
    // Money comes in from another bank. That bank's network has already said yes.
    } else if (r.type === "INWARD") {
      this.network.set(p.id, "SUCCESS");
      this.write(p.id, CLEARING, r.dst!, r.paise);
      this.move(p, "POSTED", "both sides written");
    // Money goes to another bank: take it from the sender NOW and park it in CLEARING until there is an answer.
    } else {
      this.write(p.id, r.src!, CLEARING, r.paise);
      this.move(p, "PENDING", "debited, sent to the other bank");
      this.send(p);
    }
    return p;
  }

  // Hands the payment to the "network" and decides how that goes.
  private send(p: Payment) {
    let mode = "NONE";
    // Is the visitor's trouble still active? Then this payment is hit.
    if (this.trouble.left > 0) {
      this.trouble.left--;
      mode =
        // CHAOS picks a different problem each time.
        this.trouble.mode === "CHAOS"
          ? this.pick(["DROP", "LATE", "DECLINE", "ACCEPT_THEN_TIMEOUT"])
          : this.trouble.mode;
    }
    // The other bank got the money. With ACCEPT_THEN_TIMEOUT it did, but we never hear of it.
    if (mode === "NONE" || mode === "ACCEPT_THEN_TIMEOUT") this.network.set(p.id, "SUCCESS");
    // The other bank refused.
    if (mode === "DECLINE") this.network.set(p.id, "FAILED");
    // In these three cases we hear nothing at all.
    const silent = mode === "DROP" || mode === "LATE" || mode === "ACCEPT_THEN_TIMEOUT";
    // LATE: the message arrives around the time we start asking. This is the nastiest case, because the two can cross.
    if (mode === "LATE")
      this.later.push({
        due: this.now + RECOVERY_S + (this.random() - 0.5) * 6,
        go: () => {
          // Only if nobody cancelled it in the meantime.
          if (!this.network.has(p.id)) this.network.set(p.id, "SUCCESS");
        },
      });
    // Normal answers take 1.6 to 2.6 seconds. After silence we wait RECOVERY_S and then ask.
    this.pending.push({ payment: p, ask: silent, due: this.now + (silent ? RECOVERY_S : 1.6 + this.random()) });
  }

  // The moment we learn (or ask) what happened.
  private answer(w: Wait) {
    const p = w.payment;
    if (!this.network.has(p.id)) this.network.set(p.id, "VOIDED"); // Never arrived: block it for ever, so a late copy cannot land after the refund.
    // It arrived: finished.
    if (this.network.get(p.id) === "SUCCESS")
      return this.move(p, "POSTED", w.ask ? "no reply, asked the network: it had arrived" : "the other bank confirmed");
    this.write(p.id, CLEARING, p.src!, p.paise); // Give the money back.
    // Say why, for the page.
    p.why = this.network.get(p.id) === "VOIDED" ? "NEVER_ARRIVED" : "OTHER_BANK_REFUSED";
    // The payment ends as REVERSED: the sender has everything back.
    this.move(
      p,
      "REVERSED",
      p.why === "NEVER_ARRIVED"
        ? "never arrived: cancelled and money returned"
        : "the other bank refused: money returned",
    );
  }

  // ---- The risk desk. shortcut: three plain rules instead of the real LightGBM model; the page says so.
  // The risk desk looks at every payment that landed since last time.
  private score() {
    // Take the whole list and leave an empty one, so nothing is checked twice.
    const batch = this.unseen;
    this.unseen = [];
    for (const p of batch) {
      this.scored++;
      // Skip shops, other banks, and accounts that were already reported.
      if (!p.dst || (!p.dst.startsWith("m") && !p.dst.startsWith("c")) || this.alerts.some((a) => a.account === p.dst))
        continue;
      // All money this account received in the last 90 seconds.
      const incoming = [...this.payments.values()].filter(
        (q) => q.dst === p.dst && q.state === "POSTED" && q.at > this.now - 90,
      );
      // A Set keeps each payer once, so its size is the number of DIFFERENT payers.
      const payers = new Set(incoming.map((q) => q.src ?? q.id)).size;
      // Add up the amounts.
      const total = incoming.reduce((s, q) => s + q.paise, 0);
      // Rule 1: money from an account that was already stopped.
      const passedOn = incoming.some((q) => q.src && this.alerts.some((a) => a.account === q.src));
      const before = this.balance.get(p.dst)! - total; // What the account held before this burst.
      // Rule 2: at least 4 payers, and three times more than the account had before. Neither rule fits? Then leave this customer alone.
      if (!passedOn && !(payers >= 4 && total > 3 * Math.max(before, 0))) continue;
      // Put the new alert at the front of the list.
      this.alerts.unshift({
        account: p.dst,
        score: 1,
        at: this.now,
        seconds_to_detect: this.now - p.at,
        blocked: true,
        cleared: false,
        // The reasons are written in words, because a person must be able to check the decision.
        reasons: passedOn
          ? ["received money from an account that was already stopped"]
          : [
              `${payers} different payers in 90 seconds`,
              `Rs ${Math.round(total / 100).toLocaleString("en-IN")} arrived in an almost empty account`,
            ],
      });
      // From now on this account cannot send money.
      this.blocked.add(p.dst);
      this.say(`${this.names[p.dst]} stopped at security`, "good");
    }
  }

  // ---- What the visitor can do.
  // Starts the visitor's plan. Returns a problem in words, or null when it has started.
  run(plan: Plan): string | null {
    if (this.running) return "another simulation is still running";
    this.running = true;
    this.rate = plan.rate;
    this.traffic = true;
    // t = when the first step starts; end = when the last one is over.
    let t = this.now + 0.3,
      end = t;
    // Plans one action and remembers the latest time of all of them.
    const at = (due: number, go: () => void) => {
      this.later.push({ due, go });
      end = Math.max(end, due);
    };
    // Failures start first and everything else follows at once, so a crash can hit an attack. (The real bank runs steps one after another.)
    // Sort: the "kill" steps first. true and false become 1 and 0.
    const order = [...plan.steps].sort((a, b) => Number(!a.do.startsWith("kill")) - Number(!b.do.startsWith("kill")));
    for (const s of order) {
      // The ledger stops, and starts again after the chosen time.
      if (s.do === "kill-ledger") {
        at(t, () => {
          this.ledgerUp = false;
          this.say("Ledger closed in the middle of traffic", "bad");
        });
        // Everything that waited meanwhile is sent again by tick().
        at(t + s.seconds, () => {
          this.ledgerUp = true;
          const n = this.waiting.length;
          this.say(
            `Ledger is open again. ${n} waiting payment${n === 1 ? "" : "s"} retried with the same pass`,
            "good",
          );
        });
      // The risk desk closes for a while. Payments do not wait for it.
      } else if (s.do === "kill-worker") {
        at(t, () => {
          this.workerUp = false;
          this.say("Security desk closed. Payments must continue", "bad");
        });
        at(t + s.seconds, () => {
          this.workerUp = true;
          this.say(`Security is back and checks ${this.unseen.length} missed payments`, "good");
        });
      // The next N payments to other banks go wrong.
      } else if (s.do === "bad-network") {
        at(t, () => {
          this.trouble = { mode: s.mode, left: s.payments };
          this.say(`Trouble at the other banks for the next ${s.payments} payments`, "bad");
        });
        // Make sure there is something to go wrong.
        // At most 12 extra payments to other banks, a third of a second apart.
        for (let i = 0; i < Math.min(s.payments, 12); i++)
          at(t + 0.4 + i * 0.35, () => this.pay(this.person(), null, 300_00 + this.random() * 4000_00));
      // A stuck phone: the same request with the same key, again and again.
      } else if (s.do === "same-100") {
        at(t, () => {
          // One person, one shop, one key for all copies.
          const [src, dst] = [this.person(), "s1"],
            key = `same-${this.now}`;
          // Send all copies.
          for (let i = 0; i < s.copies; i++)
            this.request({ key, type: "ON_US", src, dst, paise: Math.round(s.rupees * 100), honest: true });
          // Count what really happened, instead of claiming it.
          const done = () => {
            const made = this.keys.has(key) ? 1 : 0;
            this.say(`The same payment sent ${s.copies} times: ${made} payment made`, made === 1 ? "good" : "bad");
          };
          // If the ledger is down, report after it is back.
          if (this.ledgerUp) done();
          else this.whenOpen(done);
        });
      // The visitor's own payment. Customer 1 always pays.
      } else if (s.do === "pay") {
        at(t, () => {
          const p = this.pay(
            "c1",
            // null = somebody at another bank.
            s.to === "customer" ? "c2" : s.to === "shop" ? "s1" : null,
            Math.round(s.rupees * 100),
          );
          this.say(
            p
              ? `Your payment of Rs ${s.rupees.toLocaleString("en-IN")} left Customer 1`
              : "Your payment is waiting: the ledger is closed",
            p ? "good" : "info",
          );
        });
      // The fraud ring: many victims pay mule 1, then the money runs from mule to mule and out of the bank.
      } else if (s.do === "attack") {
        at(t, () => this.say("Fraud ring: victims start paying Mule 1", "bad"));
        let stolen = 0;
        // Each victim loses a bit more or less than the chosen amount.
        for (let i = 0; i < s.victims; i++) {
          const paise = Math.round(s.rupees * 100 * (0.5 + this.random()));
          stolen += paise;
          // About one third of the victims are at other banks (null).
          at(t + 0.3 + i * 0.45, () => this.pay(i % 11 < 7 ? this.person() : null, "m1", paise));
        }
        // The mules start two seconds after the last victim, and keep a small part for themselves.
        let start = t + s.victims * 0.45 + 2,
          carried = Math.round(stolen * 0.9);
        // The way out: mule 1 -> mule 2 -> mule 3 -> another bank.
        for (const [src, dst] of [
          ["m1", "m2"],
          ["m2", "m3"],
          ["m3", null],
        ] as const) {
          // Fix the amount now. "carried" changes in the next round of the loop.
          const paise = carried;
          at(start, () => {
            const p = this.pay(src, dst, paise);
            // Tell the visitor if this hop got through or was stopped.
            if (p)
              this.say(
                `${this.names[src]} sends Rs ${Math.round(paise / 100).toLocaleString("en-IN")} to ${dst ? this.names[dst] : "another bank"}: ${p.state === "FAILED" ? "STOPPED" : "got through"}`,
                p.state === "FAILED" ? "good" : "bad",
              );
          });
          // 5% stays with each mule.
          carried = Math.round(carried * 0.95);
          start += 1.6;
        }
      // The end-of-day file, with the visitor's mistakes in it.
      } else if (s.do === "settle") {
        // CHANGE ME: 8 = seconds before the file arrives. The bank needs some payments to other banks first: a file with
        // only one line cannot hold four mistakes.
        at(t + 8, () => {
          // The slider's name -> the official name of the mistake.
          const kinds = [
            ["drop", "MISSING_IN_SETTLEMENT"],
            ["amount", "AMOUNT_MISMATCH"],
            ["duplicate", "DUPLICATE"],
            ["unknown", "UNKNOWN_SETTLEMENT"],
          ] as const;
          this.settle(Object.fromEntries(kinds.map(([k, type]) => [type, s[k]])));
        });
      }
    }
    // Half a second after the last step, the simulation is over.
    this.later.push({
      due: end + 0.5,
      go: () => {
        this.running = false;
        this.say("Your simulation has finished", "good");
      },
    });
    return null;
  }

  // Settlement and reconciliation in small.
  private settle(planted: Record<string, number>) {
    // The network's file for the day, with the visitor's mistakes put in. Then every line is compared with our own books.
    // Only payments that went through the network appear in its file.
    const sent = [...this.payments.values()].filter((p) => p.type !== "ON_US" && p.state === "POSTED");
    // A correct file first...
    const file = sent.map((p) => ({ id: p.id, paise: p.paise }));
    // ...then take lines out of it to damage them.
    const take = (n: number) => file.splice(0, n);
    // Wrong amount: one rupee too much.
    const wrong = take(planted.AMOUNT_MISMATCH ?? 0).map((l) => ({ ...l, paise: l.paise + 100 }));
    // Written twice.
    const twice = take(planted.DUPLICATE ?? 0);
    take(planted.MISSING_IN_SETTLEMENT ?? 0); // Left out of the file.
    // Put the damaged lines back, plus lines that nobody ever sent.
    file.push(
      ...wrong,
      ...twice,
      ...twice,
      ...Array.from({ length: planted.UNKNOWN_SETTLEMENT ?? 0 }, (_, i) => ({ id: `nobody-${i}`, paise: 100_00 })),
    );

    // found counts the mistakes; seen remembers which lines we have met.
    const found: Record<string, number> = {},
      seen = new Set<string>();
    // Count one more mistake of this kind.
    const add = (type: string) => {
      found[type] = (found[type] ?? 0) + 1;
    };
    // First direction: does every line in the file fit our books?
    for (const line of file) {
      const ours = this.payments.get(line.id);
      if (!ours) add("UNKNOWN_SETTLEMENT");
      else if (seen.has(line.id)) add("DUPLICATE");
      else if (ours.paise !== line.paise) add("AMOUNT_MISMATCH");
      seen.add(line.id);
    }
    // Second direction: is every payment of ours in the file? Checking one direction only would miss these.
    for (const p of sent) if (!seen.has(p.id)) add("MISSING_IN_SETTLEMENT");
    // The shape the page shows in its table.
    this.breaks = Object.entries(found).map(([type, n]) => ({ type, state: "OPEN", n, oldest_s: 0 }));
    // The total for the news line.
    const total = Object.values(found).reduce((a, b) => a + b, 0);
    this.say(`The day's file was compared line by line: ${total} mistake${total === 1 ? "" : "s"} found`, "info");
  }

  // A person looked at the alert and says: this customer is honest.
  clear(account: string) {
    this.blocked.delete(account);
    for (const a of this.alerts)
      if (a.account === account) {
        a.cleared = true;
        a.blocked = false;
      }
    this.say(`${this.names[account]} cleared by a person and let through`, "good");
  }

  /** Real checks on this model's own books. The real bank runs 22; these are the ones a browser can do. */
  prove(): void {
    // Adds up one side of a list of lines.
    const sum = (list: SimEntry[], side: "D" | "C") => list.reduce((s, e) => s + (e.side === side ? e.paise : 0), 0);
    // by = the lines of each payment; balances = every balance worked out again from zero.
    const by = new Map<string, SimEntry[]>(),
      balances = new Map<string, number>();
    // Walk through the books once and fill both.
    for (const e of this.entries) {
      by.set(e.payment, [...(by.get(e.payment) ?? []), e]);
      balances.set(e.account, (balances.get(e.account) ?? 0) + (e.side === "C" ? e.paise : -e.paise));
    }
    const all = [...this.payments.values()];
    // How many lines a payment has. Normal = 2; given back = 4.
    const legs = (p: Payment) => (by.get(p.id) ?? []).length;
    // Each check: a sentence, and whether it is true. Nothing here trusts the stored balances; everything is recounted.
    const checks: [string, boolean][] = [
      ["All debits equal all credits, to the paisa", sum(this.entries, "D") === sum(this.entries, "C")],
      ["Both sides of every single payment are equal", [...by.values()].every((l) => sum(l, "D") === sum(l, "C"))],
      [
        "Every balance equals the sum of its entries",
        [...this.balance].every(([a, b]) => (balances.get(a) ?? 0) === b),
      ],
      ["No customer went below zero", Object.keys(this.names).every((a) => this.balance.get(a)! >= 0)],
      [
        "Every request made exactly one payment",
        new Set(this.keys.values()).size === this.payments.size && this.keys.size === this.payments.size,
      ],
      ["Refused payments moved no money", all.every((p) => p.state !== "FAILED" || legs(p) === 0)],
      ["Returned payments gave back exactly what they took", all.every((p) => p.state !== "REVERSED" || legs(p) === 4)],
      [
        "The books and the other banks agree on every payment",
        all.every(
          (p) =>
            p.type === "ON_US" ||
            p.state === "FAILED" ||
            p.state === "PENDING" ||
            (this.network.get(p.id) === "SUCCESS") === (p.state === "POSTED"),
        ),
      ],
      ["No payment is still waiting", !all.some((p) => p.state === "PENDING") && this.waiting.length === 0],
      [
        "Stopped accounts sent nothing after they were stopped",
        this.alerts.every(
          (a) => !a.blocked || !all.some((p) => p.src === a.account && p.at > a.at && p.state !== "FAILED"),
        ),
      ],
    ];
    // Turn it into the same shape the real judge uses.
    const list: Check[] = checks.map(([title, ok], i) => ({ id: `B${i + 1}`, title, status: ok ? "PASS" : "FAIL" }));
    // passed is true only when every single check passed.
    this.proof = { at: this.now, passed: list.every((c) => c.status === "PASS"), error: null, checks: list };
    this.say(
      `Final check: ${list.filter((c) => c.status === "PASS").length} of ${list.length} passed`,
      this.proof.passed ? "good" : "bad",
    );
  }

  // true when nothing is in the air and nobody is waiting. Only then does a final check make sense.
  get settled() {
    return this.ledgerUp && !this.pending.length && !this.waiting.length;
  }

  // ---- Time.
  // Things to do as soon as the ledger is back.
  private waitingForOpen: (() => void)[] = [];
  private whenOpen(go: () => void) {
    this.waitingForOpen.push(go);
  }
  // One random item of a list.
  private pick<T>(list: T[]): T {
    return list[Math.floor(this.random() * list.length)]!;
  }
  // A random customer.
  private person() {
    return `c${1 + Math.floor(this.random() * PEOPLE)}`;
  }
  // Makes a new request with its own key and sends it.
  private pay(src: string | null, dst: string | null, paise: number) {
    return this.request({
      // Time plus a random number: no two payments share a key.
      key: `k${this.now}-${this.random()}`,
      // No sender here = money coming in. No receiver here = money going out.
      type: !src ? "INWARD" : dst ? "ON_US" : "OUTWARD",
      src,
      dst,
      // At least one rupee, and always whole paise.
      paise: Math.max(100, Math.round(paise)),
      honest: true,
    });
  }

  /** Moves the bank forward by `seconds`. */
  tick(seconds: number) {
    this.now += seconds;
    // Everything whose time has come, oldest first.
    const due = this.later.filter((l) => l.due <= this.now).sort((a, b) => a.due - b.due);
    this.later = this.later.filter((l) => l.due > this.now);
    for (const l of due) l.go();
    // A closed ledger does nothing. The rest of the world goes on.
    if (this.ledgerUp) {
      // Phones that got no answer try again with the same key.
      const retry = this.waiting;
      this.waiting = [];
      for (const r of retry) this.request(r);
      for (const go of this.waitingForOpen.splice(0)) go();
      // Answers from other banks that are due now.
      for (const w of this.pending.filter((w) => w.due <= this.now)) this.answer(w);
      this.pending = this.pending.filter((w) => w.due > this.now);
    }
    // Time for the next honest payment?
    if (this.traffic && this.now >= this.nextHonest) {
      // The usual formula for random arrivals (a Poisson process): sometimes two at once, sometimes a pause, on average "rate" a second.
      this.nextHonest = this.now - Math.log(1 - this.random()) / this.rate;
      // Who pays, and how much. exp makes many small and a few big amounts, like real shopping.
      const r = this.random(),
        src = this.person(),
        size = Math.exp(5.2 + (this.random() + this.random() - 1) * 1.8) * 100;
      // 50% pay a shop, 20% another customer, 18% another bank, 12% receive money from outside.
      if (r < 0.5) this.pay(src, `s${1 + Math.floor(this.random() * SHOPS)}`, size);
      else if (r < 0.7) {
        const dst = this.person();
        if (dst !== src) this.pay(src, dst, size * 2);
      } else if (r < 0.88) this.pay(src, null, size * 3);
      else this.pay(null, src, size * 4);
    }
    // The risk desk works after the payment, never before it. So a slow desk cannot slow down a payment.
    if (this.workerUp && this.unseen.length) this.score();
  }

  // shortcut: re-reads every payment for each frame. Fine for hours of play; keep running totals if it must run for days.
  // One photo of the whole bank for the page.
  frame(): Frame {
    const all = [...this.payments.values()];
    // Counts payments and money per state or per type.
    const group = <K extends "state" | "type">(key: K, list: Payment[]) => {
      const m = new Map<string, { n: number; paise: number }>();
      for (const p of list) {
        const g = m.get(p[key]) ?? { n: 0, paise: 0 };
        g.n++;
        g.paise += p.paise;
        m.set(p[key], g);
      }
      return [...m].map(([k, v]) => ({ [key]: k, ...v })) as unknown as ({ [P in K]: string } & {
        n: number;
        paise: number;
      })[];
    };
    // The money trail: who paid stopped accounts, and whom did they pay?
    const caught = new Set(this.alerts.map((a) => a.account)),
      trail = new Map<string, Frame["trail"][number]>();
    for (const p of all) {
      // Leave out small everyday amounts, or the picture would be full of lines.
      if (p.state !== "POSTED" || p.paise < 1000_00 || !(caught.has(p.src ?? "") || caught.has(p.dst ?? ""))) continue;
      const src = p.src ?? "outside",
        dst = p.dst ?? "outside",
        t = trail.get(src + dst) ?? { src, dst, paise: 0, n: 0 };
      // Several payments between the same two accounts become one thicker line.
      t.paise += p.paise;
      t.n++;
      trail.set(src + dst, t);
    }
    // The same field names as the real bank's frame, so the page works with both.
    return {
      at: this.now,
      states: group("state", all),
      minute: group(
        // Only the last minute.
        "type",
        all.filter((p) => p.state === "POSTED" && p.at > this.now - 60),
      ),
      // The 14 payments that changed last. {...p} makes copies, so the page can never change our books.
      latest: [...all]
        .sort((a, b) => b.changed - a.changed)
        .slice(0, 14)
        .map((p) => ({ ...p })),
      // All money out and all money in. They must always be equal.
      books: {
        debits: this.entries.reduce((s, e) => s + (e.side === "D" ? e.paise : 0), 0),
        credits: this.entries.reduce((s, e) => s + (e.side === "C" ? e.paise : 0), 0),
      },
      // The browser model has no Kafka and does not measure speed.
      cdc: null,
      worker: { scored: this.scored, behind: this.unseen.length, alive: this.workerUp },
      breaks: this.breaks,
      alerts: this.alerts.map((a) => ({ ...a })),
      trail: [...trail.values()],
      names: this.names,
      p50_ms: null,
      p99_ms: null,
      events: [...this.events],
      proof: this.proof,
      traffic: this.traffic,
      rate: this.rate,
      ledger_up: this.ledgerUp,
      waiting: this.waiting.length,
      repeats: this.repeats,
      running: this.running,
    };
  }

  // Everything about one payment: its states and its lines in the books.
  trace(id: string): Trace {
    // A friendly name for each account.
    const label = (a: string) => (a === CLEARING ? "Money on its way (other banks)" : (this.names[a] ?? a));
    const entries: Entry[] = this.entries
      .filter((e) => e.payment === id)
      .map((e) => ({
        name: label(e.account),
        kind: e.account === CLEARING ? "SYSTEM" : "CUSTOMER",
        side: e.side,
        paise: e.paise,
        // The holding account's balance would only confuse, so it is not shown.
        balance: e.account === CLEARING ? null : e.balance,
        at: e.at,
      }));
    return { states: this.states.get(id) ?? [], entries };
  }
}
