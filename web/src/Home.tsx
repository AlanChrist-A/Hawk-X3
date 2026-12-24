// Home.tsx - the first page: the scroll story, the visitor's stamps, money words, and what the project is made of.
import { useState } from "react";
import type { Frame, Payment, Trace } from "./feed";
import { Story } from "./Story";
import { Icon, type IconName } from "./ui";
import { PassPaper } from "./Watch";

// The example pass in the story. Alan and the coffee shop exist only here.
// 24 December 2026, 09:41:20 in India (04:11:20 UTC). JavaScript counts months from 0, so 11 = December.
const T0 = Date.UTC(2026, 11, 24, 4, 11, 20) / 1000;
const NAMES = { a: "Alan", s: "Coffee shop" };
// 50000 paise = Rs 500.
const COFFEE: Payment = {
  id: "7c4e19d2-5b0a-4e1f-9a61-3d2f8b6c0e55",
  type: "ON_US",
  src: "a",
  dst: "s",
  paise: 50000,
  state: "POSTED",
  why: null,
  at: T0,
  changed: T0 + 0.4,
};
// Its two lines in the books: the same amount out of one account and into the other.
const TRACE: Trace = {
  states: [{ state: "POSTED", reason: null, at: T0 + 0.4 }],
  entries: [
    { name: "Alan", kind: "CUSTOMER", side: "D", paise: 50000, balance: 1250000, at: T0 },
    { name: "Coffee shop", kind: "MERCHANT", side: "C", paise: 50000, balance: 3410000, at: T0 },
  ],
};

// The six stamps. id = what App.tsx gives out; how = the text before you have it; to = where to go for it.
export const STAMPS: { id: string; icon: IconName; name: string; how: string; to: string }[] = [
  { id: "crash", icon: "tower", name: "Pulled the plug", how: "Crash the ledger", to: "break" },
  { id: "double", icon: "ticket", name: "Tried paying twice", how: "Send one payment many times", to: "break" },
  { id: "silent", icon: "signal", name: "Lost in the clouds", how: "Break the other banks", to: "break" },
  { id: "thief", icon: "shield", name: "Caught a mule", how: "Send in the fraud ring", to: "break" },
  { id: "follow", icon: "route", name: "Frequent flyer", how: "Follow a payment to its end", to: "follow" },
  { id: "audit", icon: "scale", name: "Chief auditor", how: "Prove every paisa", to: "prove" },
];

export function Passport({ got }: { got: string[] }) {
  // got = the ids of the stamps this visitor has.
  return (
    <section className="passport">
      <header>
        <h2>Your passport</h2>
        <p>
          {got.length === STAMPS.length
            ? "All six stamps. You tried everything, and the bank still has every rupee."
            : `${got.length} of ${STAMPS.length} stamps. Do each thing once to fill it.`}
        </p>
      </header>
      {/* One circle for each stamp. Each links to the place where it can be earned. */}
      <ol>
        {STAMPS.map((s, i) => {
          const has = got.includes(s.id);
          return (
            <li
              key={s.id}
              className={has ? "stamped" : ""}
              // A small, fixed tilt for each, like stamps pressed by hand.
              style={{ "--lean": `${[-7, 5, -3, 8, -5, 4][i]}deg` } as React.CSSProperties}
            >
              <a href={`#${s.to}`}>
                <Icon name={s.icon} size={34} />
                <b>{has ? s.name : s.how}</b>
                <span className="sr">{has ? "Done" : "Not done yet"}</span>
              </a>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

// The money words. CHANGE ME: add an entry here and it appears on the page.
const WORDS: { word: string; plain: string; like: string; see: string; to: string }[] = [
  {
    word: "Ledger",
    plain: "The bank’s book. Every movement of money is a line in it, and lines are never erased.",
    like: "Like a diary written in pen: a mistake is corrected with a new line, not with an eraser.",
    see: "See the lines of one payment",
    to: "follow",
  },
  {
    word: "Double entry",
    plain: "Each payment is written twice: out of one account and into another. The two sides must always be equal.",
    like: "Like pouring water between two glasses. The total stays the same.",
    see: "Compare both sides",
    to: "prove",
  },
  {
    word: "UPI",
    plain: "India’s system for sending money between bank accounts by phone, at once and at any hour.",
    like: "Like a chat app, except the message is money.",
    see: "Watch payments fly",
    to: "watch",
  },
  {
    word: "Idempotency",
    plain:
      "Doing the same thing twice has the same result as doing it once. Engineers use it so a retry never pays twice.",
    like: "Like a lift button: pressing it ten times still brings one lift.",
    see: "Send one payment 100 times",
    to: "break",
  },
  {
    word: "Pending",
    plain: "The money left the sender, but the other bank has not confirmed it. It waits in a separate account.",
    like: "Like a parcel that is with the courier: not at home, not delivered, not lost.",
    see: "Make a payment wait",
    to: "break",
  },
  {
    word: "Settlement",
    plain:
      "At the end of the day the network sends each bank a file with all payments, and the banks pay each other the difference.",
    like: "Like friends who note who paid for dinner and settle up once a month.",
    see: "Plant mistakes in the file",
    to: "break",
  },
  {
    word: "Reconciliation",
    plain: "Comparing two lists of the same payments, line by line, to find what does not match.",
    like: "Like checking your shopping bill against what is in the bag.",
    see: "See what was found",
    to: "prove",
  },
  {
    word: "Money mule",
    plain: "Someone whose account is used to receive stolen money and pass it on quickly, so it is hard to trace.",
    like: "Like a relay runner who hands on the baton before anyone sees it.",
    see: "See who was stopped",
    to: "security",
  },
];

function Words() {
  // i = which word is open.
  const [i, set] = useState(0),
    w = WORDS[i]!;
  return (
    <section className="words">
      <h2>Money words, in plain English</h2>
      <div>
        <ul>
          {WORDS.map((x, n) => (
            <li key={x.word}>
              <button aria-pressed={n === i} onClick={() => set(n)}>
                {x.word}
              </button>
            </li>
          ))}
        </ul>
        {/* key: a new word builds a new card, so it fades in. aria-live: a screen reader reads it. */}
        <article key={w.word} aria-live="polite">
          <h3>{w.word}</h3>
          <p>{w.plain}</p>
          <p className="like">{w.like}</p>
          <a className="plain" href={`#${w.to}`}>
            {w.see}
            <Icon name="next" />
          </a>
        </article>
      </div>
    </section>
  );
}

// [name, what it does, what it is made with].
const PARTS: [string, string, string][] = [
  ["Ledger", "Moves the money and keeps the books", "Java 25, Spring Boot, Postgres"],
  ["Network", "Plays the other banks, with lost and late messages", "Python, FastAPI"],
  ["News feed", "Tells every other part what the ledger did", "Debezium, Kafka"],
  ["Fraud desk", "Scores each payment and stops mules", "LightGBM"],
  ["Archive", "Keeps the full history for reports", "Spark, Iceberg"],
  ["Judge", "Compares all of them and looks for a missing paisa", "hawk prove, 22 checks"],
];
// Measured results. CAREFUL: only numbers that are written down in docs/. Never round them up.
const FACTS: [string, string][] = [
  ["100,000 payments", "made by the ledger with no lock-ups, 263 a second, and the books balanced"],
  ["89% of mule activity", "caught on later days of generated data, with 0.5% false alarms"],
  ["32 of 32 planted mistakes", "found in the settlement files, with no false alarm"],
  ["Tested on AWS", "one short run: all 12 disasters survived on the second try, then everything was removed"],
];

// The start page.
export function Home({ frame, got }: { frame: Frame | null; got: string[] }) {
  return (
    <>
      <Story
        // The pass inside the story shows Alan's coffee. PassPaper needs a frame only for the names.
        pass={<PassPaper frame={{ ...(frame ?? ({} as Frame)), names: NAMES }} payment={COFFEE} trace={TRACE} hints />}
      />
      <div className="after-story">
        <Passport got={got} />
        <Words />
        <section className="made">
          <h2>What is under the floor</h2>
          <p className="lead">
            Hawk X3 is a portfolio project. It is a complete small banking system, built the way real payment systems
            are, then attacked on purpose. The version in your browser is a small model of it.
          </p>
          <ol>
            {PARTS.map(([name, does, tech]) => (
              <li key={name}>
                <h3>{name}</h3>
                <p>{does}</p>
                <small>{tech}</small>
              </li>
            ))}
          </ol>
          <dl>
            {FACTS.map(([a, b]) => (
              <div key={a}>
                <dt>{a}</dt>
                <dd>{b}</dd>
              </div>
            ))}
          </dl>
        </section>
      </div>
    </>
  );
}
