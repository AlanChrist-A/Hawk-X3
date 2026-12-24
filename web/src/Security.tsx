// Security.tsx - who was stopped, why, and where the money came from and went.
import { useState } from "react";
import type { Actions, Frame } from "./feed";
import { Icon, clock, rupees, useStill, who } from "./ui";

// The page with the stopped accounts.
export function Security({
  frame,
  act,
  readOnly,
  real,
  moving,
}: {
  frame: Frame;
  act: Actions;
  readOnly: boolean;
  real: boolean;
  moving: boolean;
}) {
  const [problem, setProblem] = useState<string | null>(null);
  // The account the visitor clicked on.
  const [picked, setPicked] = useState<string | null>(null);
  // That one, otherwise the newest.
  const shown = frame.alerts.find((a) => a.account === picked) ?? frame.alerts[0];
  return (
    <div className="security">
      <section>
        <h2>Stopped at security</h2>
        <p className="lead">
          {real
            ? "A trained model scores every payment after it lands. A stopped account can receive money but cannot send any. A simulated reviewer clears honest customers after 20 seconds."
            : "Three simple rules stand in for the real bank's trained model here. A stopped account can receive money but cannot send any."}
        </p>
        {/* Nobody stopped: show how to change that. */}
        {!frame.alerts.length && (
          <div className="calm">
            <Icon name="shield" size={44} />
            <p>Nobody has been stopped.</p>
            <a className="go" href="#break">
              Send in a fraud ring
              <Icon name="next" />
            </a>
          </div>
        )}
        {/* One card for each stopped account. */}
        <ul className="stopped">
          {frame.alerts.map((a) => (
            <li key={a.account} className={a === shown ? "on" : ""}>
              <button className="card" aria-pressed={a === shown} onClick={() => setPicked(a.account)}>
                <Icon name={a.blocked ? "stop" : "check"} size={30} />
                <span>
                  <b>{who(frame, a.account)}</b>
                  <em>{a.cleared ? "Cleared by a person" : a.blocked ? "Cannot send money" : "Stopping now"}</em>
                </span>
                <time>{clock(a.at)}</time>
              </button>
              {/* The reasons, in words. A person must be able to check the decision. */}
              <ul>
                {a.reasons.map((r) => (
                  <li key={r}>{r.charAt(0).toUpperCase() + r.slice(1)}</li>
                ))}
              </ul>
              <p>
                Noticed {Math.max(1, Math.round(a.seconds_to_detect))} s after the payment
                {/* A person has the last word: the block can be taken back. */}
                {!readOnly && a.blocked && (
                  <button className="plain" onClick={async () => setProblem(await act.clear(a.account))}>
                    This customer is fine
                  </button>
                )}
              </p>
            </li>
          ))}
        </ul>
        <p role="alert" className="problem">
          {problem}
        </p>
      </section>
      {/* Where did the money come from, and where did it go? */}
      {shown && (
        <section className="trail">
          <h2>The money trail of {who(frame, shown.account)}</h2>
          <p className="lead">Thicker lines carried more money.</p>
          <Trail frame={frame} account={shown.account} moving={moving} />
        </section>
      )}
    </div>
  );
}

/** Payers on the left, the stopped account in the middle, receivers on the right. */
function Trail({ frame, account, moving }: { frame: Frame; account: string; moving: boolean }) {
  const still = useStill();
  // At most 8 lines on each side, or nobody could read it.
  const into = frame.trail.filter((t) => t.dst === account).slice(0, 8),
    out = frame.trail.filter((t) => t.src === account).slice(0, 8);
  // The size of the drawing grows with the number of lines. "most" is the thickest line.
  const W = 720,
    row = 58,
    H = Math.max(into.length, out.length, 4) * row,
    most = Math.max(...[...into, ...out].map((t) => t.paise), 1);
  if (!into.length && !out.length) return <p>The payments of this account are too small to draw.</p>;
  // Spread n items evenly from top to bottom.
  const y = (i: number, n: number) => ((i + 0.5) * H) / n;
  // One curved line. Its thickness shows how much money it carried.
  const line = (t: { paise: number }, i: number, n: number, side: "in" | "out") => {
    const d =
      side === "in"
        ? `M196,${y(i, n)} C280,${y(i, n)} 240,${H / 2} 300,${H / 2}`
        : `M420,${H / 2} C480,${H / 2} 440,${y(i, n)} 524,${y(i, n)}`;
    return (
      <g key={side + i} className={side}>
        <path d={d} strokeWidth={3 + (t.paise / most) * 15} style={{ animationDelay: `${i * 70}ms` }} />
        {/* A small plane flies along the line, unless motion is off. */}
        {!still && moving && (
          <path className="mini" d="M9 0 3-2-1-8-4-8-2-2-7-2-9-5-9 5-7 2-2 2-4 8-1 8 3 2Z">
            <animateMotion
              dur={`${2.4 + (i % 3) * 0.5}s`}
              begin={`${i * 0.35}s`}
              repeatCount="indefinite"
              rotate="auto"
              path={d}
            />
          </path>
        )}
      </g>
    );
  };
  // A box with a name and an amount.
  const tag = (x: number, at: number, text: string, sum: string) => (
    <g key={x + text + at} transform={`translate(${x} ${at})`}>
      <rect x={-96} y={-24} width={192} height={48} rx={6} />
      <text y={-3}>{text}</text>
      <text y={16} className="sum">
        {sum}
      </text>
    </g>
  );
  // First the lines, then the boxes on top of them.
  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      role="img"
      aria-label={`${into.length} payers sent money to ${who(frame, account)}, which sent money on to ${out.length} receivers.`}
    >
      {into.map((t, i) => line(t, i, into.length, "in"))}
      {out.map((t, i) => line(t, i, out.length, "out"))}
      {into.map((t, i) =>
        tag(100, y(i, into.length), t.src === "outside" ? "Other banks" : who(frame, t.src), rupees(t.paise)),
      )}
      {out.map((t, i) =>
        tag(620, y(i, out.length), t.dst === "outside" ? "Other banks" : who(frame, t.dst), rupees(t.paise)),
      )}
      {/* The stopped account in the middle. */}
      <g className="caught" transform={`translate(360 ${H / 2})`}>
        <rect x={-68} y={-34} width={136} height={68} rx={6} />
        <text y={7}>{who(frame, account)}</text>
      </g>
      {!out.length && (
        <text x={620} y={H / 2 + 6} className="kept">
          Nothing got out
        </text>
      )}
    </svg>
  );
}
