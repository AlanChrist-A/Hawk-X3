// Watch.tsx - the departures board and the boarding pass.
// Readable first: big rows, and the board changes only every few seconds and never while somebody points at it.
import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Actions, Frame, Payment, Trace } from "./feed";
import { Flap, Icon, STATUS, Status, because, clock, code, exact, flight, rupees, useStill, who, words } from "./ui";

const EVERY_MS = 2600; // CHANGE ME: how often the board may change.
// [state in the data, word on the button]
const FILTERS = [
  ["ALL", "All"],
  ["PENDING", "Holding"],
  ["REVERSED", "Returned"],
  ["FAILED", "Stopped"],
] as const;

// The board with the newest payments.
export function Board({
  frame,
  history,
  selected,
  onSelect,
}: {
  frame: Frame;
  history: Payment[];
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const [filter, setFilter] = useState<(typeof FILTERS)[number][0]>("ALL");
  // true while the mouse or the keyboard is on the board.
  const [reading, setReading] = useState(false);
  // The rows shown now. They change on a timer, not with every frame.
  const [rows, setRows] = useState<Payment[]>([]);
  // The newest list, always reachable for the timer without starting it again.
  const latest = useRef(history);
  latest.current = history;
  // The table body, and where each row stood before.
  const body = useRef<HTMLTableSectionElement>(null),
    tops = useRef(new Map<string, number>());
  const still = useStill();

  // Take the 8 newest rows that match the filter.
  useEffect(() => {
    const refresh = () => setRows(latest.current.filter((p) => filter === "ALL" || p.state === filter).slice(0, 8));
    refresh();
    // Somebody is reading: do not move anything.
    if (reading) return;
    const timer = setInterval(refresh, EVERY_MS);
    return () => clearInterval(timer);
  }, [filter, reading, history.length > 0]);

  // Rows that stay on the board slide to their new line instead of blinking there.
  // This trick is called FLIP: put the row in its new place, then play the move from the old one.
  useLayoutEffect(() => {
    const now = new Map<string, number>();
    // Look at every row that is on the board now.
    for (const tr of body.current?.rows ?? []) {
      const id = tr.dataset.id;
      if (!id) continue;
      now.set(id, tr.offsetTop);
      // Where was this row before?
      const before = tops.current.get(id);
      if (!still && before !== undefined && before !== tr.offsetTop)
        // Start shifted to the old place, end without a shift. That looks like sliding.
        tr.animate([{ transform: `translateY(${before - tr.offsetTop}px)` }, { transform: "none" }], {
          duration: 480,
          easing: "cubic-bezier(0.16, 1, 0.3, 1)",
        });
    }
    tops.current = now;
  }, [rows, still]);

  return (
    <section
      className="board"
      onPointerEnter={() => setReading(true)}
      onPointerLeave={() => setReading(false)}
      onFocus={() => setReading(true)}
      onBlur={() => setReading(false)}
    >
      <header>
        <h2>Departures</h2>
        {/* The filter buttons. aria-pressed tells a screen reader which one is on. */}
        <div className="tabs" role="group" aria-label="Show on the board">
          {FILTERS.map(([key, label]) => (
            <button key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}>
              {label}
            </button>
          ))}
        </div>
        <p>{reading ? "Paused while you read" : `${clock(frame.at)} IST`}</p>
      </header>
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Flight</th>
            <th>From</th>
            <th>To</th>
            <th className="num">Amount</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody ref={body}>
          {rows.map((p) => (
            <tr
              key={p.id}
              data-id={p.id}
              // mine = the chosen payment. lit = something unusual happened in the last 9 seconds.
              className={`${p.id === selected ? "mine" : ""} ${p.state !== "POSTED" && frame.at - (p.changed ?? p.at) < 9 ? "lit" : ""}`}
              onClick={() => onSelect(p.id)}
            >
              <td className="time">
                <Flap text={clock(p.changed ?? p.at)} />
              </td>
              <td className="code">
                {/* A real button, so the board also works with the keyboard. */}
                <button
                  aria-label={`Show the pass of flight ${flight(p.id)}`}
                  onClick={(e) => {
                    // Without this the row's own click would run as well.
                    e.stopPropagation();
                    onSelect(p.id);
                  }}
                >
                  <Flap text={flight(p.id)} />
                </button>
              </td>
              <td className="from">
                <Flap text={who(frame, p.src)} />
              </td>
              <td className="to">
                <Flap text={who(frame, p.dst)} />
              </td>
              <td className="num">
                <Flap text={rupees(p.paise)} />
              </td>
              <td className="state">
                <Status state={p.state} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {/* An empty board explains itself. */}
      {rows.length === 0 && (
        <p className="none">
          {filter === "ALL"
            ? "The first payments are on their way."
            : `No payment is ${FILTERS.find(([k]) => k === filter)![1].toLowerCase()} right now. Go to Break to cause one.`}
        </p>
      )}
    </section>
  );
}

/** A 2D code made from the payment's own id: the same payment always has the same code. memo: worked out once per payment, not with every frame. */
const Barcode = memo(({ id }: { id: string }) => {
  // A small hash (FNV-1a): it turns the id into numbers that look random but are always the same for this id.
  let h = 2166136261;
  const next = (i: number) => (h = Math.imul(h ^ id.charCodeAt(i % id.length) ^ i, 16777619) >>> 0) >>> 7;
  // One small square for each bit that is 1.
  const cells: string[] = [];
  for (let y = 0; y < 9; y++)
    for (let x = 9; x < 91; x++) if (next(y * 97 + x) & 1) cells.push(`M${x * 2} ${y * 5}h2v5h-2z`);
  // The long bars at both ends and next to them, as on a real pass.
  const guard = [0, 6, 10, 184, 188, 194].map(
    (x, i) => `M${x} 0h${i === 0 || i === 5 ? 4 : 2}v45h-${i === 0 || i === 5 ? 4 : 2}z`,
  );
  return (
    <svg
      className="barcode"
      viewBox="0 0 198 45"
      preserveAspectRatio="none"
      shapeRendering="crispEdges"
      aria-hidden="true"
    >
      <path d={guard.join("") + cells.join("")} />
    </svg>
  );
});

// The bank's own accounts, in words.
const SYSTEM: Record<string, string> = {
  UPI_OUTWARD_CLEARING: "Holding account",
  UPI_INWARD_RECEIVABLE: "Owed by other banks",
  CUSTOMER_DEPOSITS: "Customer money",
};
// How long it took.
const took = (s: number) => (s < 1 ? "Under 1 s" : `${s.toFixed(1)} s`);

/** What happened to this one payment, for somebody who has never seen a bank from the inside. */
// One or two sentences. They depend on the direction and on the result.
function story(p: Payment, from: string, to: string) {
  const sender = p.type === "INWARD" ? "Someone at another bank" : from,
    receiver = p.type === "OUTWARD" ? "someone at another bank" : to;
  switch (p.state) {
    case "FAILED":
      return `${sender} tried to pay ${receiver}. The bank said no before any money moved.`;
    case "PENDING":
      return `${sender} paid ${receiver}. The money has left the sender, but the other bank has not answered yet. This bank keeps asking until it knows.`;
    case "REVERSED":
      return `${sender} tried to pay ${receiver}, but the money did not get there. The sender has the full amount back.`;
    case "REFUNDED":
      return `${sender} paid ${receiver}, and the money was sent back later.`;
    default:
      return `${sender} paid ${receiver}. ${p.type === "ON_US" ? "The money left one account and entered the other in the same step." : p.type === "OUTWARD" ? "The money waited in a holding account until the other bank said yes." : `${to} has the money, and the other bank owes it to this one.`}`;
  }
}
// The note under each field, by result: [amount, end time, flight time].
const NOTES: Record<Payment["state"], [string, string, string]> = {
  POSTED: ["What the sender paid. No fee.", "When the result was certain.", "From request to result."],
  PENDING: [
    "Taken from the sender, not with the receiver yet.",
    "No answer from the other bank yet.",
    "The clock is still running.",
  ],
  REVERSED: ["Taken, then given back in full.", "When the sender had it back.", "How long the money was away."],
  FAILED: ["What the sender asked for. Nothing was taken.", "When the bank said no.", "How long the check took."],
  REFUNDED: ["Paid, then sent back.", "When the refund was made.", "From request to refund."],
};

/** The boarding pass itself. `hints` puts a note under each field; `help` is the explain button and what it opens. */
export function PassPaper({
  frame,
  payment: p,
  trace,
  hints,
  help,
  children,
}: {
  frame: Frame;
  payment: Payment;
  trace: Trace | null;
  hints?: boolean;
  help?: { open: boolean; toggle: () => void };
  children?: React.ReactNode;
}) {
  // Everything the pass needs, worked out once.
  const s = STATUS[p.state],
    from = who(frame, p.src),
    to = who(frame, p.dst),
    end = trace?.states.at(-1)?.at ?? p.changed ?? p.at,
    flying = p.state === "PENDING",
    note = NOTES[p.state],
    open = help?.open;
  // One field: label, value, and the note when explanations are on.
  const field = (label: string, value: string, hint: string) => (
    <div>
      <dt>{label}</dt>
      <dd>{value}</dd>
      {hints && <small>{hint}</small>}
    </div>
  );
  return (
    <div className="paper" key={p.id}>
      <div className="sheet">
        <div className="main">
          <header>
            <strong>{flight(p.id)}</strong>
            <Status state={p.state} />
          </header>
          {/* From where to where, as airport codes. */}
          <div className="route">
            <div>
              <b>{code(from)}</b>
              <span>{from}</span>
            </div>
            <Icon name="plane" size={34} />
            <div>
              <b>{code(to)}</b>
              <span>{to}</span>
            </div>
          </div>
          {/* The explain button is near the top, so its effect is visible at once. */}
          {help && (
            <button className="explain" aria-expanded={help.open} onClick={help.toggle}>
              <Icon name="help" />
              {help.open ? "Hide the explanation" : "Explain this pass"}
            </button>
          )}
          {open && <p className="told">{story(p, from, to)}</p>}
          <dl>
            {field("Amount", exact(p.paise), note[0])}
            {field("Checked in", clock(p.at), "When the bank got the request, in Indian time.")}
            {field(flying ? "Waiting" : "Finished", flying ? "Now" : clock(end), note[1])}
            {field("Flight time", flying ? "In the air" : took(end - p.at), note[2])}
          </dl>
          <Barcode id={p.id} />
          <p className="ref">
            <span>{p.id.length > 20 ? p.id.slice(-12).toUpperCase() : `HAWK-${p.id.slice(1).padStart(5, "0")}`}</span>
            <small>Scan once. Copies are refused.</small>
          </p>
          {open && (
            <p className="told">
              This number belongs to this payment only. If the phone sends it again, the bank recognises it and does not
              pay twice.
            </p>
          )}
        </div>
        {/* The tear-off part: the result, and the lines in the books. */}
        <div className="stub">
          <p className={`verdict ${s.tone}`}>
            <Icon name={s.icon} size={28} />
            <span>
              <b>{s.word}</b>
              {because(p) ?? s.means}
            </span>
          </p>
          {/* At most four lines: two for the payment, two if it was given back. */}
          {!!trace?.entries.length && (
            <ul className="lines">
              {trace.entries.slice(0, 4).map((e, i) => (
                <li key={i}>
                  <span>
                    {e.side === "D" ? "Out of" : "Into"}{" "}
                    {e.kind === "SYSTEM" ? (SYSTEM[e.name] ?? words(e.name)) : e.name}
                  </span>
                  <b className={e.side === "D" ? "minus" : "plus"}>
                    {e.side === "D" ? "−" : "+"}
                    {exact(e.paise)}
                  </b>
                  {e.balance !== null && <small>Balance after: {exact(e.balance)}</small>}
                </li>
              ))}
            </ul>
          )}
          {open && (
            <p className="told">
              {trace?.entries.length
                ? "These are the lines in the bank’s books. Red left an account, green entered one, and the two always add up to zero."
                : p.state === "FAILED"
                  ? "There are no lines in the books, because no money moved."
                  : "The lines in the books cannot be shown here. A recording does not include them."}
            </p>
          )}
          {children}
        </div>
      </div>
    </div>
  );
}

// The pass of the chosen payment: loads its history and holds the explain switch.
export function Pass({
  frame,
  payment: p,
  act,
  onFollow,
}: {
  frame: Frame;
  payment: Payment | null;
  act: Actions;
  onFollow?: () => void;
}) {
  const [trace, setTrace] = useState<Trace | null>(null),
    [hints, setHints] = useState(false);
  const id = p?.id,
    state = p?.state;
  useEffect(() => {
    // If the visitor picks another payment first, ignore this answer.
    let old = false;
    setTrace(null);
    if (id)
      act.trace(id).then((t) => {
        if (!old) setTrace(t);
      });
    return () => {
      old = true;
    };
  }, [id, state, act]);
  // Nothing chosen yet.
  if (!p)
    return (
      <aside className="pass">
        <p className="lead">Choose a row or click a plane to see its boarding pass.</p>
      </aside>
    );
  return (
    <aside className="pass" id="pass" aria-label="Boarding pass of the chosen payment">
      <PassPaper
        frame={frame}
        payment={p}
        trace={trace}
        hints={hints}
        help={{ open: hints, toggle: () => setHints(!hints) }}
      >
        {onFollow && (
          <button className="run" onClick={onFollow}>
            Follow this payment
            <Icon name="next" />
          </button>
        )}
      </PassPaper>
    </aside>
  );
}

// The row of numbers under the board.
export function Gauges({ frame, act, readOnly }: { frame: Frame; act: Actions; readOnly: boolean }) {
  const pending = frame.states.find((s) => s.state === "PENDING");
  return (
    <section className="gauges" aria-label="How the bank is doing">
      <dl>
        <div>
          <dt>Arrived</dt>
          <dd>{(frame.states.find((s) => s.state === "POSTED")?.n ?? 0).toLocaleString("en-IN")}</dd>
        </div>
        <div>
          <dt>Holding</dt>
          <dd>{pending ? `${pending.n} (${rupees(pending.paise)})` : "0"}</dd>
        </div>
        <div>
          <dt>Security desk</dt>
          <dd>
            {frame.worker.alive ? (frame.worker.behind > 20 ? `${frame.worker.behind} to check` : "Open") : "Closed"}
          </dd>
        </div>
        {/* Only the real bank measures speed. */}
        {frame.p50_ms !== null && (
          <div>
            <dt title="Half of the payments were faster than the first number, 99 of 100 were faster than the second">
              Time to pay, usual and slowest 1%
            </dt>
            <dd>
              {Math.round(frame.p50_ms)} / {Math.round(frame.p99_ms ?? 0)} ms
            </dd>
          </div>
        )}
        {/* How far Kafka is behind the database. Near 0 is good. */}
        {frame.cdc && (
          <div>
            <dt title="Written in Postgres, not yet confirmed by Kafka">Database to Kafka backlog</dt>
            <dd>{Math.round(frame.cdc.bytes / 1024).toLocaleString("en-IN")} KB</dd>
          </div>
        )}
      </dl>
      {/* A recording cannot be stopped, so no button there. */}
      {!readOnly && (
        <button className="plain" onClick={() => act.traffic()}>
          <Icon name={frame.traffic ? "pause" : "play"} />
          {frame.traffic ? "Stop new payments" : "Start payments again"}
        </button>
      )}
    </section>
  );
}
