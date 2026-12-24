// feed.ts - where the page gets its frames from, and where its buttons go. One frame = one photo of the bank (src/hawk/live/frame.py).
//   live   the real bank on this laptop: Server-Sent Events from the Control API
//   model  the public site: a small bank inside the browser (sim.ts)
//   tape   the public site: a recording of a real run, played back
import { useEffect, useMemo, useRef, useState } from "react";
import { SimBank } from "./sim.ts";

// One payment, exactly as the bank describes it.
export interface Payment {
  id: string;
  type: "ON_US" | "OUTWARD" | "INWARD";
  src: string | null;
  dst: string | null;
  paise: number;
  state: "PENDING" | "POSTED" | "FAILED" | "REVERSED" | "REFUNDED";
  why: string | null;
  at: number;
  changed: number;
}
// One line of the final check: PASS, FAIL or SKIP.
export interface Check {
  id: string;
  title: string;
  status: string;
}
// Everything the page needs to draw itself once. The real bank and the browser model both send this.
export interface Frame {
  at: number;
  // How many payments and how much money are in each state.
  states: { state: string; n: number; paise: number }[];
  minute: { type: string; n: number; paise: number }[];
  // The payments that changed last.
  latest: Payment[];
  books: { debits: number; credits: number };
  cdc: { bytes: number } | null; // null: the browser model has no Kafka.
  // The risk worker: how many it has checked, how many it still has to check, and whether it is running.
  worker: { scored: number; behind: number; alive: boolean };
  breaks: { type: string; state: string; n: number; oldest_s: number }[];
  // Accounts that were stopped, with the reasons.
  alerts: {
    account: string;
    score: number;
    reasons: string[];
    at: number;
    seconds_to_detect: number;
    blocked: boolean;
    cleared: boolean;
  }[];
  // The money trail between accounts.
  trail: { src: string; dst: string; paise: number; n: number }[];
  names: Record<string, string>;
  // p50 = half of the payments were faster than this. p99 = 99 of 100 were faster.
  p50_ms: number | null;
  p99_ms: number | null;
  events: { at: number; text: string; kind: "info" | "good" | "bad" }[];
  proof: { at: number; passed: boolean; error: string | null; checks: Check[] } | null;
  traffic: boolean;
  rate?: number;
  ledger_up?: boolean; // Missing in the old recording.
  waiting?: number;
  repeats?: number;
  running?: boolean; // Only the browser model knows these exactly.
}
// One line in the books.
export interface Entry {
  name: string;
  kind: string;
  side: "D" | "C";
  paise: number;
  balance: number | null;
  at: number;
}
// The full story of one payment.
export interface Trace {
  states: { state: string; reason: string | null; at: number }[];
  entries: Entry[];
}

// The same steps and limits as Step in src/hawk/live/app.py. CAREFUL: change both together.
// Every kind of trouble the visitor can choose. TypeScript knows which settings belong to which "do".
export type Step =
  | { do: "attack"; victims: number; rupees: number }
  | { do: "kill-ledger"; seconds: number }
  | { do: "kill-worker"; seconds: number }
  | { do: "bad-network"; payments: number; mode: "CHAOS" | "DROP" | "LATE" | "DECLINE" | "ACCEPT_THEN_TIMEOUT" }
  | { do: "same-100"; copies: number; rupees: number }
  | { do: "settle"; drop: number; amount: number; duplicate: number; unknown: number }
  | { do: "pay"; to: "customer" | "shop" | "bank"; rupees: number };
// What the Run button sends.
export interface Plan {
  rate: number;
  steps: Step[];
}

// true in the public build (npm run build:demo), false on the laptop.
export const DEMO = import.meta.env?.MODE === "demo";
export type Source = "live" | "model" | "tape";
// The play bar under the recording.
export interface Player {
  frames: number;
  position: number;
  playing: boolean;
  seek: (i: number) => void;
  toggle: () => void;
}
type Answer = Promise<string | null>; // null = fine, otherwise the problem in words.
// What the buttons can do. Each source (live, model, tape) has its own version, so the pages never need to ask which one it is.
export interface Actions {
  run: (p: Plan) => Answer;
  traffic: () => Answer;
  prove: () => Answer;
  clear: (account: string) => Answer;
  trace: (id: string) => Promise<Trace | null>;
}

// Sends one command to the real bank.
async function post(path: string, body?: unknown): Answer {
  const r = await fetch(`/api/${path}`, {
    method: "POST",
    // CAREFUL: X-Hawk is a safety check. Another website open in the same browser cannot send this header, so it cannot press our buttons.
    headers: { "X-Hawk": "1", "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  // No connection at all: carry on with null instead of crashing.
  }).catch(() => null);
  if (r?.ok) return null;
  // Try to read the reason from the answer.
  const why = await r?.json().catch(() => null);
  return typeof why?.detail === "string"
    ? why.detail
    : r
      ? `The bank refused this (error ${r.status}).`
      : "The bank does not answer. Is `uv run hawk live` still running?";
}

// The buttons of the real bank: each is one HTTP call.
const LIVE: Actions = {
  run: (p) => post("run", p),
  traffic: () => post("do/traffic"),
  prove: () => post("do/prove"),
  clear: (a) => post(`clear/${a}`),
  trace: (id) =>
    // One payment with its lines. null when it cannot be read.
    fetch(`/api/payment/${id}`)
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null),
};
const no = async () => "This is a recording. Switch to the browser model to try it.";
// A recording cannot be changed, so every button gives the same answer.
const TAPE: Actions = { run: no, traffic: no, prove: no, clear: no, trace: async () => null };

// A React hook: the one place that knows where frames come from.
export function useFeed() {
  const [source, setSource] = useState<Source>(DEMO ? "model" : "live");
  const [frame, setFrame] = useState<Frame | null>(null);
  const [online, setOnline] = useState(true);
  const [tape, setTape] = useState<Frame[]>([]);
  const [position, setPosition] = useState(0);
  const [playing, setPlaying] = useState(true);
  // useRef keeps the bank alive between redraws without causing one.
  const sim = useRef<SimBank | null>(null);

  // Source 1: the real bank. The server pushes a new frame about every second.
  useEffect(() => {
    if (source !== "live") return;
    const events = new EventSource("/api/stream"); // The browser reconnects by itself.
    events.onmessage = (e) => {
      setFrame(JSON.parse(e.data));
      setOnline(true);
    };
    events.onerror = () => setOnline(false);
    // React calls this when the source changes: close the line, or it would stay open for ever.
    return () => events.close();
  }, [source]);

  // Source 2: the bank in the browser.
  useEffect(() => {
    if (source !== "model") return;
    // Make the bank once and keep it, also when the visitor looks at the recording in between.
    const bank = (sim.current ??= new SimBank());
    let last = performance.now(),
      beat = 0;
    // Ten small steps a second for the bank...
    const timer = setInterval(() => {
      const t = performance.now();
      bank.tick(Math.min(1, (t - last) / 1000)); // A sleeping tab continues where it was instead of jumping ahead.
      last = t;
      // ...but only every third one is drawn. That saves work for the browser.
      if (beat++ % 3 === 0) setFrame(bank.frame());
    }, 100);
    return () => clearInterval(timer);
  }, [source]);

  // Source 3: the recording. It is loaded only when somebody asks for it (1.6 MB).
  useEffect(() => {
    if (source !== "tape") return;
    if (!tape.length)
      fetch("./recording.json")
        .then((r) => r.json())
        .then(setTape)
        .catch(() => setOnline(false));
  }, [source, tape]);

  // Move the recording forward while it plays.
  useEffect(() => {
    if (source !== "tape" || !tape.length || !playing) return;
    const timer = setInterval(
      () =>
        setPosition((p) => {
          // At the end: stop, and stay on the last picture.
          if (p + 1 >= tape.length) {
            setPlaying(false);
            return p;
          }
          return p + 1;
        }),
      500,
    ); // CHANGE ME: replay speed. One recorded second every half second.
    return () => clearInterval(timer);
  }, [source, tape, playing]);

  // The buttons of the browser bank. useMemo makes this object once, so effects that depend on it do not run again.
  const model = useMemo<Actions>(
    () => ({
      run: async (p) => sim.current!.run(p),
      traffic: async () => {
        const b = sim.current!;
        b.traffic = !b.traffic;
        return null;
      },
      clear: async (a) => {
        sim.current!.clear(a);
        return null;
      },
      trace: async (id) => sim.current!.trace(id),
      prove: async () => {
        // Like the real one: stop new traffic, let everything land, then check.
        const b = sim.current!,
          flowing = b.traffic;
        if (b.running) return "Wait until your simulation has finished.";
        b.traffic = false;
        b.say("Traffic paused. Everything still flying must land first");
        // Wait until every plane has landed, but at most 30 seconds.
        for (let i = 0; i < 300 && !b.settled; i++) await new Promise((r) => setTimeout(r, 100));
        b.prove();
        b.traffic = flowing;
        return null;
      },
    }),
    [],
  );

  // Play and pause. At the end, Play starts again from the beginning.
  const toggle = () => {
    if (!playing && position + 1 >= tape.length) setPosition(0);
    setPlaying(!playing);
  };
  const player: Player | null =
    source === "tape" ? { frames: tape.length, position, playing, seek: setPosition, toggle } : null;
  // What App.tsx gets.
  return {
    source,
    setSource,
    frame: source === "tape" ? (tape[position] ?? null) : frame,
    online,
    player,
    act: source === "live" ? LIVE : source === "model" ? model : TAPE,
  };
}
