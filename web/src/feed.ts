// feed.ts - where the page gets its frames from, and where its buttons go. One frame = one photo of the bank (src/hawk/live/frame.py).
//   live   the real bank on this laptop: Server-Sent Events from the Control API
//   model  the public site: a small bank inside the browser (sim.ts)
//   tape   the public site: a recording of a real run, played back
import { useEffect, useMemo, useRef, useState } from "react";
import { SimBank } from "./sim.ts";

export interface Payment {
  id: string; type: "ON_US" | "OUTWARD" | "INWARD"; src: string | null; dst: string | null; paise: number;
  state: "PENDING" | "POSTED" | "FAILED" | "REVERSED" | "REFUNDED"; why: string | null; at: number; changed: number;
}
export interface Check { id: string; title: string; status: string }
export interface Frame {
  at: number;
  states: { state: string; n: number; paise: number }[];
  minute: { type: string; n: number; paise: number }[];
  latest: Payment[];
  books: { debits: number; credits: number };
  cdc: { bytes: number } | null; // null: the browser model has no Kafka.
  worker: { scored: number; behind: number; alive: boolean };
  breaks: { type: string; state: string; n: number; oldest_s: number }[];
  alerts: { account: string; score: number; reasons: string[]; at: number; seconds_to_detect: number; blocked: boolean; cleared: boolean }[];
  trail: { src: string; dst: string; paise: number; n: number }[];
  names: Record<string, string>;
  p50_ms: number | null;
  p99_ms: number | null;
  events: { at: number; text: string; kind: "info" | "good" | "bad" }[];
  proof: { at: number; passed: boolean; error: string | null; checks: Check[] } | null;
  traffic: boolean;
  rate?: number;
  ledger_up?: boolean; // Missing in the old recording.
  waiting?: number; repeats?: number; running?: boolean; // Only the browser model knows these exactly.
}
export interface Entry { name: string; kind: string; side: "D" | "C"; paise: number; balance: number | null; at: number }
export interface Trace { states: { state: string; reason: string | null; at: number }[]; entries: Entry[] }

// The same steps and limits as Step in src/hawk/live/app.py. CAREFUL: change both together.
export type Step =
  | { do: "attack"; victims: number; rupees: number }
  | { do: "kill-ledger"; seconds: number }
  | { do: "kill-worker"; seconds: number }
  | { do: "bad-network"; payments: number; mode: "CHAOS" | "DROP" | "LATE" | "DECLINE" | "ACCEPT_THEN_TIMEOUT" }
  | { do: "same-100"; copies: number; rupees: number }
  | { do: "settle"; drop: number; amount: number; duplicate: number; unknown: number }
  | { do: "pay"; to: "customer" | "shop" | "bank"; rupees: number };
export interface Plan { rate: number; steps: Step[] }

export const DEMO = import.meta.env?.MODE === "demo";
export type Source = "live" | "model" | "tape";
export interface Player { frames: number; position: number; playing: boolean; seek: (i: number) => void; toggle: () => void }
type Answer = Promise<string | null>; // null = fine, otherwise the problem in words.
export interface Actions { run: (p: Plan) => Answer; traffic: () => Answer; prove: () => Answer; clear: (account: string) => Answer; trace: (id: string) => Promise<Trace | null> }

async function post(path: string, body?: unknown): Answer {
  const r = await fetch(`/api/${path}`, {
    method: "POST", headers: { "X-Hawk": "1", "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined,
  }).catch(() => null);
  if (r?.ok) return null;
  const why = await r?.json().catch(() => null);
  return typeof why?.detail === "string" ? why.detail : r ? `The bank refused this (error ${r.status}).` : "The bank does not answer. Is `uv run hawk live` still running?";
}

const LIVE: Actions = {
  run: (p) => post("run", p), traffic: () => post("do/traffic"), prove: () => post("do/prove"), clear: (a) => post(`clear/${a}`),
  trace: (id) => fetch(`/api/payment/${id}`).then((r) => (r.ok ? r.json() : null)).catch(() => null),
};
const no = async () => "This is a recording. Switch to the browser model to try it.";
const TAPE: Actions = { run: no, traffic: no, prove: no, clear: no, trace: async () => null };

export function useFeed() {
  const [source, setSource] = useState<Source>(DEMO ? "model" : "live");
  const [frame, setFrame] = useState<Frame | null>(null);
  const [online, setOnline] = useState(true);
  const [tape, setTape] = useState<Frame[]>([]);
  const [position, setPosition] = useState(0);
  const [playing, setPlaying] = useState(true);
  const sim = useRef<SimBank | null>(null);

  useEffect(() => {
    if (source !== "live") return;
    const events = new EventSource("/api/stream"); // The browser reconnects by itself.
    events.onmessage = (e) => { setFrame(JSON.parse(e.data)); setOnline(true); };
    events.onerror = () => setOnline(false);
    return () => events.close();
  }, [source]);

  useEffect(() => {
    if (source !== "model") return;
    const bank = (sim.current ??= new SimBank());
    let last = performance.now(), beat = 0;
    const timer = setInterval(() => {
      const t = performance.now();
      bank.tick(Math.min(1, (t - last) / 1000)); // A sleeping tab continues where it was instead of jumping ahead.
      last = t;
      if (beat++ % 3 === 0) setFrame(bank.frame());
    }, 100);
    return () => clearInterval(timer);
  }, [source]);

  useEffect(() => {
    if (source !== "tape") return;
    if (!tape.length) fetch("./recording.json").then((r) => r.json()).then(setTape).catch(() => setOnline(false));
  }, [source, tape]);

  useEffect(() => {
    if (source !== "tape" || !tape.length || !playing) return;
    const timer = setInterval(() => setPosition((p) => {
      if (p + 1 >= tape.length) { setPlaying(false); return p; }
      return p + 1;
    }), 500); // CHANGE ME: replay speed. One recorded second every half second.
    return () => clearInterval(timer);
  }, [source, tape, playing]);

  const model = useMemo<Actions>(() => ({
    run: async (p) => sim.current!.run(p),
    traffic: async () => { const b = sim.current!; b.traffic = !b.traffic; return null; },
    clear: async (a) => { sim.current!.clear(a); return null; },
    trace: async (id) => sim.current!.trace(id),
    prove: async () => { // Like the real one: stop new traffic, let everything land, then check.
      const b = sim.current!, flowing = b.traffic;
      if (b.running) return "Wait until your simulation has finished.";
      b.traffic = false;
      b.say("Traffic paused. Everything still flying must land first");
      for (let i = 0; i < 300 && !b.settled; i++) await new Promise((r) => setTimeout(r, 100));
      b.prove();
      b.traffic = flowing;
      return null;
    },
  }), []);

  const toggle = () => { if (!playing && position + 1 >= tape.length) setPosition(0); setPlaying(!playing); };
  const player: Player | null = source === "tape" ? { frames: tape.length, position, playing, seek: setPosition, toggle } : null;
  return { source, setSource, frame: source === "tape" ? tape[position] ?? null : frame, online, player, act: source === "live" ? LIVE : source === "model" ? model : TAPE };
}
