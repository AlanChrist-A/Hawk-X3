// Break.tsx - the visitor builds a simulation: what goes wrong, how badly, how busy the bank is. Then it runs.
import { useState } from "react";
import type { Actions, Frame, Step } from "./feed";
import { Icon, Rolling, Slider, clock, rupees, type IconName, glide } from "./ui";

// All the names a step can have.
type Kind = Step["do"];
// The settings each trouble starts with. CHANGE ME: the page and the model both use these.
const START: { [K in Kind]: Extract<Step, { do: K }> } = {
  attack: { do: "attack", victims: 11, rupees: 6000 },
  "kill-ledger": { do: "kill-ledger", seconds: 6 },
  "kill-worker": { do: "kill-worker", seconds: 10 },
  "bad-network": { do: "bad-network", payments: 15, mode: "CHAOS" },
  "same-100": { do: "same-100", copies: 100, rupees: 42 },
  settle: { do: "settle", drop: 1, amount: 1, duplicate: 1, unknown: 1 },
  pay: { do: "pay", to: "shop", rupees: 500 },
};
// The seven kinds of trouble: icon, what goes wrong, and what to look for.
const TROUBLES: { kind: Kind; icon: IconName; title: string; what: string; watch: string }[] = [
  {
    kind: "attack",
    icon: "person",
    title: "Fraud ring",
    what: "Victims pay a mule account, which tries to pass the money on.",
    watch: "Mule 1 should be stopped at security before the money leaves.",
  },
  {
    kind: "kill-ledger",
    icon: "tower",
    title: "Ledger crash",
    what: "The core of the bank is killed while money is moving.",
    watch: "Planes queue at the barrier. When it opens, each goes through once.",
  },
  {
    kind: "bad-network",
    icon: "signal",
    title: "Trouble at other banks",
    what: "Payments to other banks get lost, late or refused.",
    watch: "Planes circle in the holding pattern, then land or come back with the money.",
  },
  {
    kind: "same-100",
    icon: "ticket",
    title: "Same payment, many times",
    what: "A stuck phone sends one payment again and again.",
    watch: "One pass is accepted. Every copy bounces off.",
  },
  {
    kind: "kill-worker",
    icon: "shield",
    title: "Security desk closed",
    what: "The fraud checks stop. Payments carry on.",
    watch: "Combine it with the fraud ring: the mule may get away, until security is back.",
  },
  {
    kind: "settle",
    icon: "file",
    title: "Mistakes in the day's file",
    what: "The network's end-of-day file arrives with wrong lines.",
    watch: "The bank compares every line. The mistakes appear under Prove.",
  },
  {
    kind: "pay",
    icon: "plane",
    title: "Your own payment",
    what: "Customer 1 sends the amount you choose.",
    watch: "Find your payment on the board and follow it.",
  },
];
// Ready-made combinations for people who build their own.
const PRESETS: { name: string; rate: number; kinds: Kind[] }[] = [
  { name: "Theft while security is closed", rate: 2, kinds: ["kill-worker", "attack"] },
  { name: "Crash during a payment storm", rate: 6, kinds: ["kill-ledger", "same-100"] },
];
// One click = one disaster. For people who do not want to set anything.
const MISSIONS: { name: string; ask: string; icon: IconName; rate: number; kinds: Kind[] }[] = [
  {
    name: "Pull the plug",
    ask: "Can money vanish when the bank dies for 6 seconds?",
    icon: "tower",
    rate: 4,
    kinds: ["kill-ledger"],
  },
  {
    name: "Send in thieves",
    ask: "Can a fraud ring get the money out in time?",
    icon: "person",
    rate: 3,
    kinds: ["attack"],
  },
  {
    name: "Pay 100 times",
    ask: "Will a stuck phone pay for one coffee a hundred times?",
    icon: "ticket",
    rate: 3,
    kinds: ["same-100"],
  },
  {
    name: "Cut the phone lines",
    ask: "What happens to money when the other bank goes silent?",
    icon: "signal",
    rate: 3,
    kinds: ["bad-network"],
  },
  {
    name: "Spoil the day's file",
    ask: "Will the bank notice mistakes in the list from the network?",
    icon: "file",
    rate: 3,
    kinds: ["settle"],
  },
  {
    name: "Everything at once",
    ask: "Can the bank survive all of it together?",
    icon: "bolt",
    rate: 5,
    kinds: ["kill-ledger", "kill-worker", "bad-network", "same-100", "attack"],
  },
];
// What the bank did, in plain words, and the idea from finance behind it.
const LESSON: Record<Kind, [string, string]> = {
  "kill-ledger": [
    "The bank was dead, so phones got no answer and tried again with the same pass. Each payment counted once.",
    "Banks call this all-or-nothing: a payment is written completely, or not at all.",
  ],
  attack: [
    "Many people paid one account in a short time. That pattern gave the mule away, and its outgoing payments were blocked.",
    "Real banks watch how money moves, not only who sends it.",
  ],
  "same-100": [
    "The first copy was paid. The bank recognised every other copy by its pass and refused to pay again.",
    "This is why you are not charged twice when an app hangs and you press Pay again.",
  ],
  "bad-network": [
    "The bank did not guess. It parked the money, asked the network what happened, then finished the payment or gave the money back.",
    "On your bank statement you know this as “pending”.",
  ],
  "kill-worker": [
    "Payments carried on while nobody checked them. When security came back, it checked what it had missed.",
    "Paying and checking are separate, so a problem in one does not stop the other.",
  ],
  settle: [
    "The bank compared the day’s file with its own books, line by line, and listed what did not match.",
    "This comparison is called reconciliation. Banks do it every day.",
  ],
  pay: ["Your payment took the same route as everyone else’s.", "Follow it to see both lines in the books."],
};
// A started simulation: when, what the counters showed at that moment, and which troubles.
export interface Run {
  at: number;
  n: Record<string, number>;
  kinds: Kind[];
}
// Look for the bank's own "finished" message that came after the start.
export const finished = (frame: Frame, run: Run) =>
  frame.events.some((e) => e.at >= run.at && /simulation (has finished|stopped)/.test(e.text));

// Small helpers that write a slider's value with its unit.
const s = (v: number) => `${v} seconds`,
  rs = (v: number) => "₹" + v.toLocaleString("en-IN"),
  n = (one: string) => (v: number) => `${v} ${one}${v === 1 ? "" : "s"}`;

// The sliders that belong to one kind of trouble.
function Settings({ step, set }: { step: Step; set: (s: Step) => void }) {
  // TypeScript knows inside each case which settings exist.
  switch (step.do) {
    case "attack":
      return (
        <>
          <Slider
            label="Victims"
            min={3}
            max={20}
            value={step.victims}
            unit={(v) => `${v} people`}
            // Copy the step and change one value. React needs a new object to notice the change.
            onChange={(victims) => set({ ...step, victims })}
          />
          <Slider
            label="Each loses about"
            min={500}
            max={20000}
            step={500}
            value={step.rupees}
            unit={rs}
            onChange={(v) => set({ ...step, rupees: v })}
          />
        </>
      );
    case "kill-ledger":
      return (
        <Slider
          label="Closed for"
          min={1}
          max={20}
          value={step.seconds}
          unit={s}
          onChange={(seconds) => set({ ...step, seconds })}
        />
      );
    case "kill-worker":
      return (
        <Slider
          label="Closed for"
          min={2}
          max={40}
          value={step.seconds}
          unit={s}
          onChange={(seconds) => set({ ...step, seconds })}
        />
      );
    // How many payments go wrong, and how.
    case "bad-network":
      return (
        <>
          <Slider
            label="Payments hit"
            min={1}
            max={50}
            value={step.payments}
            unit={n("payment")}
            onChange={(payments) => set({ ...step, payments })}
          />
          <Choice
            label="What happens to them"
            value={step.mode}
            onChange={(mode) => set({ ...step, mode })}
            options={[
              ["CHAOS", "A mix"],
              ["DROP", "Lost"],
              ["LATE", "Late"],
              ["DECLINE", "Refused"],
              ["ACCEPT_THEN_TIMEOUT", "Paid, but no reply"],
            ]}
          />
        </>
      );
    case "same-100":
      return (
        <>
          <Slider
            label="Sent"
            min={2}
            max={200}
            value={step.copies}
            unit={n("time")}
            onChange={(copies) => set({ ...step, copies })}
          />
          <Slider
            label="Amount"
            min={1}
            max={5000}
            value={step.rupees}
            unit={rs}
            onChange={(v) => set({ ...step, rupees: v })}
          />
        </>
      );
    // Four sliders of the same kind, made from a list.
    case "settle":
      return (
        <>
          {(
            [
              ["drop", "Lines left out"],
              ["amount", "Wrong amounts"],
              ["duplicate", "Lines written twice"],
              ["unknown", "Lines nobody sent"],
            ] as const
          ).map(([k, label]) => (
            <Slider
              key={k}
              label={label}
              min={0}
              max={3}
              value={step[k]}
              unit={String}
              onChange={(v) => set({ ...step, [k]: v })}
            />
          ))}
        </>
      );
    case "pay":
      return (
        <>
          <Choice
            label="To"
            value={step.to}
            onChange={(to) => set({ ...step, to })}
            options={[
              ["shop", "Shop 1"],
              ["customer", "Customer 2"],
              ["bank", "Another bank"],
            ]}
          />
          <Slider
            label="Amount"
            min={1}
            max={100000}
            step={1}
            value={step.rupees}
            unit={rs}
            onChange={(v) => set({ ...step, rupees: v })}
          />
        </>
      );
  }
}
// A row of choices where only one can be on (radio buttons).
function Choice<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: [T, string][];
  onChange: (v: T) => void;
}) {
  return (
    <fieldset className="choice">
      <legend>{label}</legend>
      {options.map(([v, text]) => (
        <label key={v}>
          <input type="radio" name={label} checked={v === value} onChange={() => onChange(v)} />
          <span>{text}</span>
        </label>
      ))}
    </fieldset>
  );
}

// "run: before" renames it: the run that was started before this moment.
export function Break({
  frame,
  act,
  real,
  readOnly,
  run: before,
  setRun,
  children,
}: {
  // The airfield. It stands between the buttons and the result: choose, watch, read.
  children: React.ReactNode;
  frame: Frame;
  act: Actions;
  real: boolean;
  readOnly: boolean;
  run: Run | null;
  setRun: (r: Run) => void;
}) {
  // The settings of all seven, even those that are switched off.
  const [steps, setSteps] = useState(START);
  // Which troubles are on. A Set holds each one at most once.
  const [on, setOn] = useState<Set<Kind>>(new Set(["attack"]));
  // How many honest payments a second.
  const [rate, setRate] = useState(3);
  // A message from the bank when it refuses.
  const [problem, setProblem] = useState<string | null>(null);
  // Switch one trouble on or off. delete() tells us if it was there.
  const flip = (k: Kind) =>
    setOn((o) => {
      const c = new Set(o);
      if (!c.delete(k)) c.add(k);
      return c;
    });
  // How many payments have this state now.
  const count = (state: string) => frame.states.find((x) => x.state === state)?.n ?? 0;
  // The chosen troubles, in the order of the list.
  const chosen = TROUBLES.filter((t) => on.has(t.kind));
  // The real bank accepts 6 steps at once; the limit is in app.py.
  const limit = real && chosen.length > 6,
    busy = readOnly || !!frame.running;

  // Start a simulation: from a big button (standard settings) or from the builder (own settings).
  const launch = async (kinds: Kind[], rate: number, all = START) => {
    // Remember the counters BEFORE the start, so we can show only what changed.
    const next = {
      at: frame.at,
      n: Object.fromEntries(["POSTED", "REVERSED", "FAILED"].map((x) => [x, count(x)])),
      kinds,
    };
    // Ask the bank. The answer is null, or a reason why not.
    const why = await act.run({ rate, steps: kinds.map((k) => all[k]) });
    setProblem(why);
    if (!why) {
      setRun(next);
      // Show the planes: that is where it happens.
      glide(".airfield");
    }
  };
  // How many since the start. max: never show a negative number.
  const since = (x: string) => Math.max(0, count(x) - (before?.n[x] ?? 0));
  // Is it over, and which news lines belong to it?
  const done = !!before && finished(frame, before),
    news = before ? frame.events.filter((e) => e.at >= before.at) : [];
  // CAREFUL: worked out from the books, not assumed. If it is not 0, the page says so.
  const lost = frame.books.debits - frame.books.credits;

  return (
    <div className="break">
      <div className="content">
        {/* The big buttons: one click, one disaster. */}
        <section className="missions" id="missions">
          <h2>{before ? "Try another one" : "Pick a disaster"}</h2>
          {readOnly && (
            <p className="problem">This is a recording. Switch to the browser model at the top to break something.</p>
          )}
          <ul>
            {MISSIONS.map((m) => (
              <li key={m.name}>
                <button disabled={busy} onClick={() => launch(m.kinds, m.rate)}>
                  <Icon name={m.icon} size={34} />
                  <b>{m.name}</b>
                  <span>{m.ask}</span>
                  <i>
                    {frame.running ? "Wait" : "Start"}
                    <Icon name="next" />
                  </i>
                </button>
              </li>
            ))}
          </ul>
          <p role="alert" className="problem">
            {problem}
          </p>
        </section>
      </div>
      {children}
      <div className="content">
        {/* The result, as soon as something was started. */}
        {before && (
          <section className="result" aria-live="polite">
            <h2>{done ? (lost ? "The books do not match" : "The bank survived") : "Watch the planes"}</h2>
            <dl>
              <div className={lost ? "lost bad" : "lost"}>
                <dt>Money lost</dt>
                <dd>{rupees(Math.abs(lost))}</dd>
              </div>
              {(
                [
                  ["Arrived", since("POSTED")],
                  ["Holding now", count("PENDING")],
                  ["Returned", since("REVERSED")],
                  ["Stopped", since("FAILED")],
                ] as const
              ).map(([label, v]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>
                    <Rolling value={v} show={(x) => Math.round(x)} />
                  </dd>
                </div>
              ))}
            </dl>
            {/* On the left what happened, on the right what it means. */}
            <div className="story-of">
              <ol className="news">
                {[...news]
                  .reverse()
                  .slice(0, 5)
                  .map((e) => (
                    <li key={e.at + e.text} className={e.kind}>
                      <time>{clock(e.at)}</time>
                      <span>{e.text}</span>
                    </li>
                  ))}
              </ol>
              {/* While it runs: what to look for. Afterwards: what the bank did, and the idea behind it. */}
              <div className="lesson">
                {done
                  ? before.kinds.map((k) => (
                      <p key={k}>
                        <b>{TROUBLES.find((t) => t.kind === k)!.title}</b>
                        {LESSON[k][0]} <em>{LESSON[k][1]}</em>
                      </p>
                    ))
                  : before.kinds.map((k) => (
                      <p key={k}>
                        <b>Look for</b>
                        {TROUBLES.find((t) => t.kind === k)!.watch}
                      </p>
                    ))}
              </div>
            </div>
            {/* What to do next. */}
            {done && (
              <p className="buttons">
                <a className="run" href="#prove">
                  <Icon name="scale" />
                  Count every rupee
                </a>
                <a className="plain" href="#follow">
                  Follow one payment
                  <Icon name="next" />
                </a>
                {/* The buttons are above the airfield, so offer a way back up. */}
                <button className="plain" onClick={() => glide("#missions")}>
                  Try another disaster
                </button>
              </p>
            )}
          </section>
        )}
        {/* For people who want to choose everything themselves. Closed at first, so the page stays simple. */}
        <details className="own">
          <summary>
            <span>Build your own disaster</span>
            <small>Choose from seven kinds of trouble and set how bad each one is</small>
          </summary>
          <div className="builder">
            <section className="troubles">
              <ul>
                {TROUBLES.map((t) => (
                  <li key={t.kind} className={on.has(t.kind) ? "on" : ""}>
                    <label className="pick">
                      <input type="checkbox" checked={on.has(t.kind)} onChange={() => flip(t.kind)} />
                      <Icon name={t.icon} size={30} />
                      <span>
                        <b>{t.title}</b>
                        {t.what}
                      </span>
                      <i className="tick">
                        <Icon name="check" size={20} />
                      </i>
                    </label>
                    {/* inert: the settings of a switched-off trouble cannot be clicked or reached with Tab. */}
                    <div className="settings" inert={!on.has(t.kind)}>
                      <div>
                        <div className="fields">
                          <Settings step={steps[t.kind]} set={(x) => setSteps((all) => ({ ...all, [t.kind]: x }))} />
                        </div>
                        <p className="watch">
                          <b>Watch for:</b> {t.watch}
                        </p>
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            </section>
            {/* What will happen when you press Run. */}
            <section className="plan">
              <h2>Your flight plan</h2>
              <ol>
                {chosen.map((t) => (
                  <li key={t.kind}>
                    <Icon name={t.icon} />
                    {t.title}
                  </li>
                ))}
                {!chosen.length && <li className="nothing">Only normal traffic</li>}
              </ol>
              <Slider
                label="How busy is the bank?"
                min={0.5}
                max={8}
                step={0.5}
                value={rate}
                unit={(v) => `${v} a second`}
                onChange={setRate}
              />
              <button
                className="run"
                onClick={() =>
                  launch(
                    chosen.map((t) => t.kind),
                    rate,
                    steps,
                  )
                }
                disabled={busy || limit}
              >
                <Icon name="play" />
                {frame.running ? "Running" : "Run it"}
              </button>
              {limit && <p className="problem">The real bank takes 6 at a time. Remove one.</p>}
              <p className="how">
                {real
                  ? "This acts on the real bank on this laptop. It does the steps one after another."
                  : "This runs in your browser. Crashes start first, so the rest happens while things are broken."}
              </p>
              <h3>Or start from one of these</h3>
              <ul className="presets">
                {PRESETS.map((p) => (
                  <li key={p.name}>
                    <button
                      className="plain"
                      onClick={() => {
                        setOn(new Set(p.kinds));
                        setRate(p.rate);
                      }}
                    >
                      {p.name}
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          </div>
        </details>
      </div>
    </div>
  );
}
