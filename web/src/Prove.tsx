// Prove.tsx - the final check: do the books balance, and does everybody else agree with them?
import { useEffect, useState } from "react";
import type { Actions, Frame } from "./feed";
import { Icon, Rolling, age, clock, exact, words } from "./ui";

// The official name of each mistake -> plain words.
const MISTAKE: Record<string, string> = {
  AMOUNT_MISMATCH: "Amount is different",
  DUPLICATE: "Same line written twice",
  MISSING_IN_SETTLEMENT: "Missing from the file",
  UNKNOWN_SETTLEMENT: "Nobody here sent this",
  MISSING_IN_LEDGER: "Missing from our books",
  TIMING: "Will be in tomorrow's file",
  MISSING_IN_NETWORK: "The network does not know it",
  STATUS_MISMATCH: "The two sides disagree on the result",
};

export function Prove({
  frame,
  act,
  readOnly,
  real,
  earn,
}: {
  earn: (id: string) => void;
  frame: Frame;
  act: Actions;
  readOnly: boolean;
  real: boolean;
}) {
  // A message when the check could not run.
  const [problem, setProblem] = useState<string | null>(null);
  // When the visitor asked for a check. It lets us recognise the new result.
  const [asked, setAsked] = useState<number | null>(null);
  // gap = what is missing. In a correct bank it is always 0.
  const { debits, credits } = frame.books,
    gap = debits - credits,
    proof = frame.proof,
    passed = proof?.checks.filter((c) => c.status === "PASS").length ?? 0,
    skipped = proof?.checks.filter((c) => c.status === "SKIP").length ?? 0;
  // Asked, no error, and no result yet that is newer than the question.
  const busy = asked !== null && !problem && (proof?.at ?? 0) <= asked;
  // The stamp: only for a check this visitor started, and only when it passed.
  useEffect(() => {
    if (asked !== null && !busy && proof?.passed) earn("audit");
  }, [asked, busy]);
  // Forget the old message, remember the time, ask the bank.
  const go = async () => {
    setProblem(null);
    setAsked(frame.at);
    setProblem(await act.prove());
  };
  return (
    <div className="prove">
      {/* A pair of scales. It tilts when the two sides differ. */}
      <section className={gap ? "scales off" : "scales"} aria-label="The balance">
        <div
          className="beam"
          style={{ "--tilt": `${Math.max(-7, Math.min(7, Math.sign(gap) * 7))}deg` } as React.CSSProperties}
        >
          <div>
            <span>All money out</span>
            <b>
              <Rolling value={debits} show={exact} />
            </b>
          </div>
          <i aria-hidden="true">{gap ? "≠" : "="}</i>
          <div>
            <span>All money in</span>
            <b>
              <Rolling value={credits} show={exact} />
            </b>
          </div>
        </div>
        <p>
          {gap
            ? `The books differ by ${exact(Math.abs(gap))}.`
            : "Every rupee that left an account arrived in another one."}
        </p>
      </section>
      {/* The button that starts the check. */}
      <section className="check">
        <header>
          <div>
            <h2>The final check</h2>
            <p className="lead">
              {real
                ? "Compares the books with the network, Kafka and the settlement files. New payments pause meanwhile."
                : "New payments pause, everything in the air lands, then the books are checked line by line."}
            </p>
          </div>
          {!readOnly && (
            <button className="run" onClick={go} disabled={busy}>
              <Icon name="scale" />
              {busy ? "Checking" : "Prove every paisa"}
            </button>
          )}
        </header>
        <p role="alert" className="problem">
          {problem}
        </p>
        {/* The result: a big stamp, then every single check. */}
        {proof && (
          <>
            <p className={proof.passed ? "stamp ok" : "stamp stop"} key={proof.at}>
              <Icon name={proof.passed ? "check" : "stop"} size={40} />
              <span>
                <b>{proof.passed ? "Nothing was lost" : "Something does not add up"}</b>
                {proof.error ??
                  `${passed} of ${proof.checks.length} checks passed${skipped ? `, ${skipped} not run` : ""}, at ${clock(proof.at)}`}
              </span>
            </p>
            <ol className="checks" key={`c${proof.at}`}>
              {proof.checks.map((c, i) => (
                <li key={c.id} className={c.status.toLowerCase()} style={{ animationDelay: `${i * 60}ms` }}>
                  <Icon name={c.status === "PASS" ? "check" : c.status === "SKIP" ? "next" : "stop"} />
                  <span>{c.title}</span>
                  <b>{c.status === "PASS" ? "Passed" : c.status === "SKIP" ? "Not run" : "Failed"}</b>
                </li>
              ))}
            </ol>
            {/* Be honest about checks that did not run. */}
            {proof.checks.some((c) => c.status === "SKIP") && (
              <p className="how">
                The checks that did not run need Spark and take several minutes. Run them with{" "}
                <code>uv run hawk prove --catch-up-lake</code>.
              </p>
            )}
          </>
        )}
        {/* The model checks less than the real bank, so say so. */}
        {!real && (
          <p className="how">
            The browser model runs 10 checks. The real bank runs 22, and passed all of them after each of 12 crash
            scenarios on 23 December 2026.
          </p>
        )}
      </section>
      {/* What the comparison with the day's file found. */}
      <section className="file">
        <h2>Mistakes found in the day's file</h2>
        {frame.breaks.length ? (
          <table>
            <thead>
              <tr>
                <th>What is wrong</th>
                <th>State</th>
                <th className="num">Lines</th>
                {real && <th className="num">Oldest</th>}
              </tr>
            </thead>
            <tbody>
              {frame.breaks.map((b) => (
                <tr key={b.type + b.state}>
                  <td>{MISTAKE[b.type] ?? words(b.type)}</td>
                  <td>{words(b.state)}</td>
                  <td className="num">{b.n}</td>
                  {real && <td className="num">{age(b.oldest_s)}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p>
            None found. To plant some, choose <a href="#break">Spoil the day's file</a> on Break.
          </p>
        )}
      </section>
    </div>
  );
}
