// Follow.tsx - one payment, step by step, with the real lines from the books.
import { useEffect, useState } from "react";
import type { Actions, Entry, Frame, Payment, Trace } from "./feed";
import { Icon, STATUS, Status, because, exact, flight, rupees, useStill, who, whom, type IconName } from "./ui";
import { Pass } from "./Watch";

interface Stop { icon: IconName; title: string; plain: string; engineer: string; entries: Entry[]; at: number | null; tone?: string }
const SYSTEM: Record<string, string> = { UPI_OUTWARD_CLEARING: "On its way to other banks", UPI_INWARD_RECEIVABLE: "Owed to us by other banks" };

function stops(f: Frame, p: Payment, t: Trace | null): Stop[] {
  const from = who(f, p.src), to = whom(f, p.dst), s = STATUS[p.state], first = t?.entries.slice(0, 2) ?? [], rest = t?.entries.slice(2) ?? [];
  const list: Stop[] = [{ icon: "ticket", title: "Check-in", at: p.at, entries: [], plain: `${from} asks to send ${rupees(p.paise)} to ${to}. The request gets a pass that can be scanned once.`, engineer: "The client sends an Idempotency-Key. The key and the payment are saved in the same database transaction, so a retry finds the first answer." }];
  if (p.state === "FAILED") return [...list, { icon: "stop", title: "Stopped", tone: s.tone, at: t?.states.at(-1)?.at ?? p.changed, entries: [], plain: `${because(p) ?? s.means} No money moved.`, engineer: `State FAILED, reason ${p.why ?? "unknown"}. No ledger entry was written.` }];
  list.push({ icon: "tower", title: "Ledger", at: first[0]?.at ?? p.at, entries: first, plain: "The bank writes two lines at the same moment: money out of one account, the same money into another.", engineer: "One journal, one debit and one credit. Postgres refuses to commit a journal whose sides differ." });
  if (p.type === "OUTWARD") {
    list.push({ icon: "hold", title: "In the air", at: t?.states[0]?.at ?? null, entries: [], tone: p.state === "PENDING" ? "wait" : undefined,
      plain: p.state === "PENDING" ? "The other bank has not answered yet. The money is parked, so nobody can spend it twice." : "The money waited in a holding account until the other bank's answer was certain.",
      engineer: "State PENDING. A timeout is not a failure: the bank asks for the status, and cancels at the network before it gives money back." });
    if (p.state !== "PENDING") list.push({ icon: s.icon, title: s.word, tone: s.tone, at: t?.states.at(-1)?.at ?? p.changed, entries: rest, plain: `${because(p) ?? ""} ${s.means}`.trim(), engineer: `State ${p.state}${t?.states.at(-1)?.reason ? `, reason: ${t.states.at(-1)!.reason}` : ""}.${rest.length ? " The first two lines stay. Two opposite lines undo them." : ""}` });
  } else list.push({ icon: s.icon, title: s.word, tone: s.tone, at: t?.states.at(-1)?.at ?? p.changed, entries: rest, plain: s.means, engineer: `State ${p.state}. An event goes to Kafka from the same transaction, so the books and the event cannot disagree.` });
  return list;
}

export function Follow({ frame, payment: p, history, act, onSelect, earn }: { earn: (id: string) => void; frame: Frame; payment: Payment | null; history: Payment[]; act: Actions; onSelect: (id: string) => void }) {
  const [trace, setTrace] = useState<Trace | null>(null);
  const [step, setStep] = useState(0);
  const [playing, setPlaying] = useState(true);
  const still = useStill();
  const id = p?.id, state = p?.state;
  useEffect(() => { setStep(0); setPlaying(true); setTrace(null); }, [id]);
  useEffect(() => { let old = false; if (id) act.trace(id).then((t) => { if (!old) setTrace(t); }); return () => { old = true; }; }, [id, state, act]);
  const list = p ? stops(frame, p, trace) : [], last = list.length - 1;
  useEffect(() => {
    if (!playing || still) return;
    if (step >= last) { if (state !== "PENDING") setPlaying(false); return; }
    const timer = setTimeout(() => setStep(step + 1), 2600); // CHANGE ME: how long each step stays.
    return () => clearTimeout(timer);
  }, [playing, step, last, still, state]);
  useEffect(() => { if (last > 0 && step >= last && state !== "PENDING") earn("follow"); }, [step, last, state]);
  const go = (i: number) => { setPlaying(false); setStep(Math.max(0, Math.min(last, i))); };
  // One example of each ending, so there is always something interesting to follow.
  const examples = (["PENDING", "REVERSED", "FAILED", "POSTED"] as const).flatMap((x) => history.filter((h) => h.state === x && h.id !== id).slice(0, 2));
  if (!p) return <p className="lead">The first payment is on its way.</p>;
  const at = Math.min(step, last), now = list[at]!;

  return (
    <div className="follow">
      <div className="journey">
        <h2>{who(frame, p.src)} sends {rupees(p.paise)} to {whom(frame, p.dst)}</h2>
        <ol className="line" style={{ "--n": list.length, "--at": at } as React.CSSProperties}>
          {list.map((x, i) => <li key={x.title} className={`${i <= at ? "done" : ""} ${i === at ? "here" : ""} ${x.tone ?? ""}`}><button aria-current={i === at ? "step" : undefined} onClick={() => go(i)}><span><Icon name={x.icon} size={26} /></span>{x.title}</button></li>)}
          <li className="flyer" aria-hidden="true"><Icon name="plane" size={40} /></li>
        </ol>
        <section className="scene" key={id! + at} aria-live="polite">
          <h3>{now.title}{now.at !== null && at > 0 && <small>{(now.at - p.at) < 1 ? "less than a second after check-in" : `${(now.at - p.at).toFixed(1)} seconds after check-in`}</small>}</h3>
          <p>{now.plain}</p>
          {now.entries.length > 0 && (
            <ul className="entries">{now.entries.map((e, i) => (
              <li key={i} className={e.side === "D" ? "out" : "in"}><span>{e.side === "D" ? "Money out" : "Money in"}</span><b>{e.kind === "SYSTEM" ? SYSTEM[e.name] ?? e.name : e.name}</b><strong>{e.side === "D" ? "−" : "+"}{exact(e.paise)}</strong><small>{e.balance !== null ? `Balance after: ${exact(e.balance)}` : "The bank's own holding account"}</small></li>
            ))}</ul>
          )}
          <details><summary>For engineers</summary><p>{now.engineer}</p></details>
        </section>
        <div className="steps">
          <button className="plain" onClick={() => go(at - 1)} disabled={at === 0}><Icon name="prev" />Back</button>
          <button className="go" onClick={() => go(at + 1)} disabled={at >= last}>Next step<Icon name="next" /></button>
          <button className="plain" onClick={() => { if (at >= last) setStep(0); setPlaying(!playing || at >= last); }}><Icon name={playing && at < last ? "pause" : "play"} />{playing && at < last ? "Pause" : at >= last ? "Play again" : "Play"}</button>
        </div>
        {examples.length > 0 && <><h3 className="other">Follow another one</h3>
          <ul className="examples">{examples.slice(0, 6).map((x) => <li key={x.id}><button onClick={() => onSelect(x.id)}><b>{flight(x.id)}</b><span>{who(frame, x.src)} to {whom(frame, x.dst)}</span><span>{rupees(x.paise)}</span><Status state={x.state} /></button></li>)}</ul></>}
      </div>
      <Pass frame={frame} payment={p} act={act} />
    </div>
  );
}
