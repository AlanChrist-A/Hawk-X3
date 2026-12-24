// Airfield.tsx - the moving picture: every payment is a plane.
//   customers' terminal -> the ledger (passes are scanned) -> shops, another customer, or the runway to other banks.
//   Holding pattern = PENDING.  Flying back = REVERSED.  Security stand = FAILED.  Barrier down = the ledger is killed.
// The ground is SVG, the planes are drawn on a canvas on top. The board under it says the same things in words, so the canvas is hidden
// from screen readers.
// CHANGE ME: speeds are in SPEED, sizes in sizeOf().
import { useEffect, useMemo, useRef, useState } from "react";
import type { Frame, Payment } from "./feed";
import { useStill } from "./ui";

type P = readonly [number, number];
type Dot = { x: number; y: number; a: number };
interface Field {
  W: number; H: number; gates: number; ledger: P; stop: number; // stop: how far before the ledger's middle the barrier is.
  out: (g: number) => P[]; home: (g: number) => P[]; shop: (g: number) => P[]; security: (n: number) => P[]; up: P[]; down: P[];
  hold: { x: number; y: number; rx: number; ry: number }; exit: P;
}
const WIDE: Field = {
  W: 1200, H: 430, gates: 5, ledger: [470, 215], stop: 78,
  out: (g) => [[128, 95 + g * 60], [200, 95 + g * 60], [200, 215], [470, 215]],
  home: (g) => [[470, 215], [600, 215], [600, 395], [240, 395], [240, 95 + g * 60], [128, 95 + g * 60]],
  shop: (g) => [[470, 215], [600, 215], [600, 340], [970, 340], [970, 312 + (g % 3) * 40], [1060, 312 + (g % 3) * 40]],
  security: (n) => [[470, 215], [728 + (n % 3) * 44, 215]],
  up: [[470, 215], [600, 215], [600, 78], [1010, 78]], down: [[1290, 50], [470, 50], [470, 215]],
  hold: { x: 1040, y: 190, rx: 112, ry: 42 }, exit: [1320, 70],
};
const TALL: Field = {
  W: 400, H: 610, gates: 5, ledger: [200, 405], stop: 66,
  out: (g) => [[60 + g * 70, 560], [60 + g * 70, 505], [200, 505], [200, 405]],
  home: (g) => [[200, 405], [200, 325], [362, 325], [362, 505], [60 + g * 70, 505], [60 + g * 70, 560]],
  shop: (g) => [[200, 405], [200, 325], [40 + (g % 3) * 32, 325], [40 + (g % 3) * 32, 262]],
  security: (n) => [[200, 405], [100 - (n % 3) * 32, 405]],
  up: [[200, 405], [200, 98], [330, 98]], down: [[470, 70], [240, 70], [240, 405]],
  hold: { x: 312, y: 205, rx: 60, ry: 38 }, exit: [480, 92],
};

const bend = (pts: P[], r = 26) => { // A path with rounded corners.
  let d = `M${pts[0]![0]},${pts[0]![1]}`;
  for (let i = 1; i < pts.length - 1; i++) {
    const [a, b, c] = [pts[i - 1]!, pts[i]!, pts[i + 1]!];
    const back = Math.hypot(a[0] - b[0], a[1] - b[1]), on = Math.hypot(c[0] - b[0], c[1] - b[1]), k = Math.min(r, back / 2, on / 2);
    if (k < 1) continue;
    d += ` L${b[0] + ((a[0] - b[0]) / back) * k},${b[1] + ((a[1] - b[1]) / back) * k} Q${b[0]},${b[1]} ${b[0] + ((c[0] - b[0]) / on) * k},${b[1] + ((c[1] - b[1]) / on) * k}`;
  }
  const z = pts[pts.length - 1]!;
  return `${d} L${z[0]},${z[1]}`;
};
const sampled = new Map<string, Dot[]>();
const dots = (d: string): Dot[] => { // The path as a list of points 3 px apart, each with its direction.
  const known = sampled.get(d);
  if (known) return known;
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", d);
  const long = path.getTotalLength(), list: Dot[] = [];
  for (let s = 0; s <= long; s += 3) {
    const p = path.getPointAtLength(s), q = path.getPointAtLength(Math.min(long, s + 2)), o = path.getPointAtLength(Math.max(0, s - 2));
    list.push({ x: p.x, y: p.y, a: Math.atan2(q.y - o.y, q.x - o.x) });
  }
  if (sampled.size < 400) sampled.set(d, list);
  return list;
};

type Leg = "out" | "up" | "hold" | "exit" | "down" | "home" | "shop" | "security" | "back";
interface Plane { id: string | null; p: Payment | null; leg: Leg; line: Dot[]; s: number; gate: number; x: number; y: number; a: number; high: number; alpha: number; rest: number; size: number; slot: number }
interface Ticket { x: number; y: number; vx: number; vy: number; spin: number; a: number; life: number }

const SPEED = { ground: 100, air: 200, hold: 72 }; // Pixels per second. CHANGE ME: bigger = faster planes.
const sizeOf = (paise: number) => Math.min(1.45, 0.72 + Math.log10(Math.max(paise / 100, 10)) * 0.13);
const INK = "#15181c", TAIL = { ON_US: "#ffffff", OUTWARD: "#1c5fd1", INWARD: "#0b7a4b" };
const SHAPE = "M17 0 C17 -2 14 -3 10 -3 L4 -3 L-4 -15 L-8 -15 L-4 -3 L-11 -3 L-14 -7 L-17 -7 L-15 0 L-17 7 L-14 7 L-11 3 L-4 3 L-8 15 L-4 15 L4 3 L10 3 C14 3 17 2 17 0 Z";

export function Airfield({ frame, selected, onSelect, paused }: { frame: Frame; selected: string | null; onSelect: (id: string) => void; paused: boolean }) {
  const box = useRef<HTMLDivElement>(null), canvas = useRef<HTMLCanvasElement>(null);
  const [tall, setTall] = useState(() => innerWidth < 760);
  const still = useStill();
  const field = tall ? TALL : WIDE;
  const world = useRef({ planes: [] as Plane[], tickets: [] as Ticket[], seen: new Set<string>(), known: new Map<string, Payment>(), flash: 0, bad: false, turn: 0, first: true, lastEvent: 0, stopped: 0, open: true, waiting: 0 });
  const live = useRef({ field, still, paused, selected });
  live.current = { field, still, paused, selected };
  const open = frame.ledger_up ?? !/ledger killed/i.test([...frame.events].reverse().find((e) => /ledger (killed|is back)/i.test(e.text))?.text ?? "");
  const holding = frame.states.find((s) => s.state === "PENDING")?.n ?? 0;
  const waiting = frame.waiting ?? 0;

  useEffect(() => {
    const watch = new ResizeObserver(([e]) => setTall(e!.contentRect.width < 760));
    watch.observe(box.current!);
    return () => watch.disconnect();
  }, []);
  useEffect(() => { world.current.planes = []; world.current.first = true; world.current.seen.clear(); }, [tall]); // The routes moved: start clean.

  // ---- A new frame: new payments get a plane, known planes learn their new state.
  useEffect(() => {
    const w = world.current, f = live.current.field;
    w.open = open;
    w.waiting = waiting;
    const fresh: Payment[] = [];
    for (const p of [...frame.latest].reverse()) {
      w.known.set(p.id, p);
      if (!w.seen.has(p.id)) { w.seen.add(p.id); if (!w.first || p.state === "PENDING") fresh.push(p); }
    }
    if (w.known.size > 600) for (const id of [...w.known.keys()].slice(0, 200)) { w.known.delete(id); w.seen.delete(id); }
    for (const p of fresh) {
      const ghost = p.src ? w.planes.find((x) => !x.id && x.leg === "out") : undefined; // A plane that was already queueing at the barrier.
      if (ghost) { ghost.id = p.id; ghost.p = p; ghost.size = sizeOf(p.paise); continue; }
      if (w.planes.length > 70) continue; // CAREFUL: the picture may skip a plane when it is very busy. The board and the books never do.
      const plane = make(f, p, w.turn++);
      if (w.first) Object.assign(plane, { leg: "hold", s: Math.random() * 6 });
      w.planes.push(plane);
    }
    // Clients still waiting for the closed ledger: planes without a payment.
    const ghosts = w.planes.filter((x) => !x.id).length;
    for (let i = ghosts; i < Math.min(waiting, 12); i++) w.planes.push({ ...make(f, null, w.turn++) });
    if (!waiting && open) w.planes = w.planes.filter((x) => x.id || x.leg !== "out" || x.s < 40);
    // "The same payment sent 100 times": the refused copies bounce off the scanner.
    const e = frame.events[frame.events.length - 1], copies = e && e.at > w.lastEvent ? +(e.text.match(/sent (\d+) times/)?.[1] ?? 0) : 0;
    if (copies && !w.first && !live.current.still) {
      for (let i = 0; i < Math.min(copies - 1, 60); i++) w.tickets.push({ x: f.ledger[0] - 40, y: f.ledger[1] - 20, vx: -60 - Math.random() * 260, vy: -160 - Math.random() * 260, spin: (Math.random() - 0.5) * 14, a: 0, life: 1.8 + Math.random() });
      w.flash = 1; w.bad = true;
    }
    if (e) w.lastEvent = Math.max(w.lastEvent, e.at);
    w.first = false;
  }, [frame, open, waiting]);

  // ---- 60 times a second: move and draw.
  useEffect(() => {
    const el = canvas.current!, g = el.getContext("2d")!, shape = new Path2D(SHAPE);
    let raf = 0, last = performance.now(), visible = true;
    const eye = new IntersectionObserver(([e]) => { visible = e!.isIntersecting; });
    eye.observe(el);
    const loop = (t: number) => {
      raf = requestAnimationFrame(loop);
      const dt = Math.min(0.05, (t - last) / 1000);
      last = t;
      if (!visible) return;
      const { field: f, still, paused, selected } = live.current, w = world.current;
      const scale = (el.clientWidth / f.W) * Math.min(2, devicePixelRatio), width = Math.round(f.W * scale), height = Math.round(f.H * scale);
      if (el.width !== width || el.height !== height) { el.width = width; el.height = height; }
      if (!paused) step(w, f, dt, still);
      g.setTransform(scale, 0, 0, scale, 0, 0);
      g.clearRect(0, 0, f.W, f.H);
      if (w.flash > 0.02) { // The scanner's light.
        g.globalAlpha = w.flash;
        g.fillStyle = w.bad ? "#e5322d" : "#1fa866";
        g.beginPath(); g.roundRect(f.ledger[0] - 52, f.ledger[1] + 30, 104, 8, 4); g.fill();
      }
      for (const a of w.planes) {
        const known = a.id ? w.known.get(a.id) : null, k = a.size * (1 + a.high * 0.28), mine = a.id && a.id === selected;
        if (a.alpha <= 0.02) continue;
        g.globalAlpha = a.alpha * 0.2;
        g.fillStyle = INK;
        g.save(); g.translate(a.x + 3 + a.high * 16, a.y + 4 + a.high * 24); g.rotate(a.a); g.scale(k, k); g.fill(shape); g.restore(); // Shadow: further away = higher.
        g.globalAlpha = a.alpha;
        g.save(); g.translate(a.x, a.y);
        if (mine) { g.strokeStyle = INK; g.fillStyle = "#ffc61a"; g.lineWidth = 2.5; g.beginPath(); g.arc(0, 0, 25 * k, 0, 7); g.fill(); g.stroke(); }
        g.rotate(a.a); g.scale(k, k);
        g.fillStyle = known?.state === "FAILED" && a.leg === "security" ? "#e5322d" : known?.state === "REVERSED" && a.leg === "back" ? "#ffc61a" : "#fff";
        g.strokeStyle = INK; g.lineWidth = 1.7 / k; g.lineJoin = "round";
        g.fill(shape); g.stroke(shape);
        g.fillStyle = TAIL[a.p?.type ?? "ON_US"];
        g.beginPath(); g.moveTo(-9, 0); g.lineTo(-15, -6); g.lineTo(-13, 0); g.lineTo(-15, 6); g.closePath(); g.fill(); g.stroke();
        g.restore();
      }
      for (const c of w.tickets) {
        g.globalAlpha = Math.min(1, c.life); g.save(); g.translate(c.x, c.y); g.rotate(c.a);
        g.fillStyle = "#fff"; g.strokeStyle = INK; g.lineWidth = 1.4; g.beginPath(); g.roundRect(-10, -6, 20, 12, 2); g.fill(); g.stroke();
        g.strokeStyle = "#e5322d"; g.lineWidth = 2; g.beginPath(); g.moveTo(-6, -3); g.lineTo(6, 3); g.stroke(); g.restore();
      }
      g.globalAlpha = 1;
    };
    raf = requestAnimationFrame(loop);
    return () => { cancelAnimationFrame(raf); eye.disconnect(); };
  }, []);

  const click = (e: React.MouseEvent) => {
    const r = canvas.current!.getBoundingClientRect(), x = ((e.clientX - r.left) / r.width) * field.W, y = ((e.clientY - r.top) / r.height) * field.H;
    const near = world.current.planes.filter((a) => a.id && a.alpha > 0.3).map((a) => [Math.hypot(a.x - x, a.y - y), a.id!] as const).sort((a, b) => a[0] - b[0])[0];
    if (near && near[0] < 44) onSelect(near[1]);
  };

  return (
    <div className={tall ? "airfield tall" : "airfield"} ref={box}>
      <Ground field={field} tall={tall} open={open} waiting={waiting} holding={holding} worker={frame.worker.alive} stopped={frame.alerts.filter((a) => a.blocked).length} />
      <canvas ref={canvas} aria-hidden="true" onClick={click} />
    </div>
  );
}

const lerp = (a: number, b: number, k: number) => a + (b - a) * k;

function make(f: Field, p: Payment | null, turn: number): Plane {
  const gate = turn % f.gates, down = p && !p.src, line = dots(bend(down ? f.down : f.out(gate)));
  return { id: p?.id ?? null, p, leg: down ? "down" : "out", line, s: 0, gate, x: line[0]!.x, y: line[0]!.y, a: line[0]!.a, high: down ? 1 : 0, alpha: 0, rest: 0, size: sizeOf(p?.paise ?? 500_00), slot: turn };
}

type World = { planes: Plane[]; tickets: Ticket[]; known: Map<string, Payment>; flash: number; bad: boolean; stopped: number; open: boolean };

function step(w: World, f: Field, dt: number, still: boolean) {
  w.flash *= Math.exp(-dt * 5);
  const go = (a: Plane, leg: Leg, pts: P[] | Dot[]) => { a.leg = leg; a.s = 0; a.rest = 0; a.line = "a" in pts[0]! ? (pts as Dot[]) : dots(bend(pts as P[])); };
  // From wherever the plane is now, one smooth curve to a new place. It keeps its direction, so it never jumps or snaps round.
  const curve = (a: Plane, to: P, heading: number): Dot[] => {
    const k = Math.hypot(to[0] - a.x, to[1] - a.y) * 0.45, list: Dot[] = [];
    const [x1, y1, x2, y2] = [a.x + Math.cos(a.a) * k, a.y + Math.sin(a.a) * k, to[0] - Math.cos(heading) * k, to[1] - Math.sin(heading) * k];
    for (let i = 0; i <= 60; i++) { const t = i / 60, u = 1 - t; list.push({ x: u * u * u * a.x + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t * t * t * to[0], y: u * u * u * a.y + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t * t * t * to[1], a: 0 }); }
    for (let i = 0; i <= 60; i++) { const p = list[Math.max(0, i - 1)]!, q = list[Math.min(60, i + 1)]!; list[i]!.a = Math.atan2(q.y - p.y, q.x - p.x); }
    return list;
  };
  // The queue at the closed barrier: first come, first in line.
  const queue = w.planes.filter((a) => a.leg === "out").sort((a, b) => (a.line.length * 3 - a.s) - (b.line.length * 3 - b.s));
  const place = new Map(queue.map((a, i) => [a, i]));

  for (const a of w.planes) {
    const now = a.id ? w.known.get(a.id) ?? a.p : null;
    a.alpha = Math.min(1, a.alpha + dt * 4);
    if (a.leg === "hold") { // Round and round until the other bank answers.
      const h = f.hold;
      a.s += (SPEED.hold / ((h.rx + h.ry) / 2)) * dt * (still ? 0 : 1);
      const x = h.x + Math.cos(a.s) * h.rx, y = h.y + Math.sin(a.s) * h.ry, k = still ? 1 : 1 - Math.exp(-dt * 3);
      a.a = Math.atan2(Math.cos(a.s) * h.ry, -Math.sin(a.s) * h.rx);
      a.x = lerp(a.x, x, k); a.y = lerp(a.y, y, k); a.high = lerp(a.high, 1, k);
      if (now?.state === "POSTED") go(a, "exit", curve(a, f.exit, 0));
      else if (now && now.state !== "PENDING") go(a, "back", curve(a, f.ledger, f.W > 500 ? Math.PI : Math.PI / 2));
      continue;
    }
    const long = a.line.length * (a.leg === "exit" || a.leg === "back" ? 1 : 3), air = a.leg === "exit" || a.leg === "back" || a.leg === "down";
    const steps = a.leg === "exit" || a.leg === "back";
    let end = long;
    if (a.leg === "out" && !w.open) end = Math.min(long, long - f.stop - (place.get(a) ?? 0) * 34);
    const speed = steps ? 23 : a.leg === "up" ? lerp(SPEED.ground, SPEED.air * 1.2, Math.max(0, a.s / long - 0.45) * 1.8) : air ? lerp(SPEED.air, SPEED.ground, a.s / long) : SPEED.ground;
    if (a.s < end) a.s = still ? end : Math.min(end, a.s + speed * dt);
    const d = a.line[Math.min(a.line.length - 1, Math.max(0, Math.floor(a.s / (steps ? 1 : 3))))]!, turn = still ? 1 : 1 - Math.exp(-dt * 12);
    a.x = lerp(a.x, d.x, still ? 1 : 1 - Math.exp(-dt * 16)); a.y = lerp(a.y, d.y, still ? 1 : 1 - Math.exp(-dt * 16));
    a.a += Math.atan2(Math.sin(d.a - a.a), Math.cos(d.a - a.a)) * turn;
    const far = a.s / long;
    a.high = a.leg === "up" ? Math.max(0, (far - 0.72) / 0.28) : a.leg === "down" ? Math.max(0, 1 - far * 2.2) : a.leg === "back" ? Math.max(0, 1 - far * 1.3) : a.leg === "exit" ? 1 : lerp(a.high, 0, turn);
    if (Math.abs(a.x - f.ledger[0]) < 50 && Math.abs(a.y - f.ledger[1]) < 44) a.alpha = Math.max(0, a.alpha - dt * 14); // Under the roof.
    if (a.s < long - 1) continue;

    if (a.leg === "out" || a.leg === "down") { // The scanner. From here on the plane goes where the books say.
      if (!now) { a.rest += dt; continue; } // Its payment never came: it fades out under the roof.
      w.flash = 1; w.bad = now.state === "FAILED";
      if (now.state === "FAILED") go(a, "security", f.security(w.stopped++));
      else if (now.type === "OUTWARD") go(a, "up", f.up);
      else if (now.dst && /shop/i.test(names.get(now.dst) ?? "")) go(a, "shop", f.shop(a.slot));
      else go(a, "home", f.home((a.gate + 2) % f.gates));
    } else if (a.leg === "up") {
      if (now?.state === "POSTED") go(a, "exit", curve(a, f.exit, 0));
      else { a.leg = "hold"; a.s = Math.atan2(a.y - f.hold.y, a.x - f.hold.x); }
    } else if (a.leg === "back") go(a, "home", f.home(a.gate));
    else { a.rest += dt; if (a.rest > (a.leg === "security" ? 5 : still ? 2.5 : 0.35)) a.alpha -= dt * 8; }
  }
  w.planes = w.planes.filter((a) => a.rest === 0 || a.alpha > 0);
  for (const c of w.tickets) { c.vy += 620 * dt; c.x += c.vx * dt; c.y += c.vy * dt; c.a += c.spin * dt; c.life -= dt; }
  w.tickets = w.tickets.filter((c) => c.life > 0);
}

export const names = new Map<string, string>(); // Filled by App: account id -> name.

function Ground({ field: f, tall, open, waiting, holding, worker, stopped }: { field: Field; tall: boolean; open: boolean; waiting: number; holding: number; worker: boolean; stopped: number }) {
  const [lx, ly] = f.ledger;
  const roads = useMemo(() => [...Array.from({ length: f.gates }, (_, g) => bend(f.out(g))), ...Array.from({ length: f.gates }, (_, g) => bend(f.home(g))), ...[0, 1, 2].map((g) => bend(f.shop(g))), bend(f.security(2)), bend(f.up), bend(f.down)], [f]);
  const runway = tall ? { x: 226, y: 48, w: 200, h: 72 } : { x: 560, y: 28, w: 660, h: 72 };
  const T = (p: { x: number; y: number; children: React.ReactNode; big?: boolean; soft?: boolean; anchor?: "start" | "middle" | "end" }) =>
    <text x={p.x} y={p.y} textAnchor={p.anchor ?? "middle"} className={`${p.big ? "big" : ""} ${p.soft ? "soft" : ""}`}>{p.children}</text>;
  return (
    <svg viewBox={`0 0 ${f.W} ${f.H}`} role="img" aria-label={`Airfield. Ledger ${open ? "open" : `closed, ${waiting} payments waiting`}. ${holding} payments in the holding pattern. Security desk ${worker ? "open" : "closed"}, ${stopped} accounts stopped.`}>
      <rect width={f.W} height={f.H} fill="var(--grass)" />
      <g className="mown">{Array.from({ length: Math.ceil(f.W / 80) }, (_, i) => <rect key={i} x={i * 80} width={40} height={f.H} />)}</g>
      <g fill="none" strokeLinecap="round" strokeLinejoin="round">
        {roads.map((d) => <path key={d} d={d} stroke="var(--tar-edge)" strokeWidth={36} />)}
        {roads.map((d) => <path key={d} d={d} stroke="var(--tar)" strokeWidth={31} />)}
        {roads.map((d) => <path key={d} d={d} stroke="var(--sign)" strokeWidth={1.8} strokeDasharray="9 9" />)}
      </g>
      <g>
        <rect x={runway.x} y={runway.y} width={runway.w} height={runway.h} rx={5} fill="var(--runway)" />
        {Array.from({ length: Math.floor(runway.w / 46) }, (_, i) => <rect key={i} x={runway.x + 48 + i * 46} y={runway.y + runway.h / 2 - 1.5} width={24} height={3} fill="#fff" />)}
        {[0, 1, 2, 3, 4, 5].map((i) => <rect key={i} x={runway.x + 10} y={runway.y + 9 + i * 10} width={24} height={4} fill="#fff" />)}
      </g>
      <ellipse className={holding ? "holding on" : "holding"} cx={f.hold.x} cy={f.hold.y} rx={f.hold.rx} ry={f.hold.ry} />
      {tall ? <>
        <T x={f.hold.x} y={f.hold.y - 2} big>{holding}</T><T x={f.hold.x} y={f.hold.y + 18}>holding</T>
        <T x={300} y={32}>Runway to other banks</T>
        <Hall x={14} y={196} w={118} h={62} /><T x={73} y={233} big>Shops</T>
        <Hall x={0} y={562} w={400} h={60} /><T x={200} y={597} big>Customers</T>
        <rect x={14} y={374} width={116} height={62} rx={6} className="stand" /><T x={72} y={366}>Security: {stopped}</T>
      </> : <>
        <T x={f.hold.x} y={f.hold.y + 1} big>{holding}</T><T x={f.hold.x} y={f.hold.y + 21}>in holding pattern</T>
        <T x={890} y={21}>Runway to and from other banks</T>
        <Hall x={0} y={62} w={126} h={306} /><g transform="translate(66 215) rotate(-90)"><T x={0} y={8} big>Customers</T></g>
        <Hall x={1064} y={282} w={140} h={140} /><T x={1133} y={359} big>Shops</T>
        <rect x={700} y={178} width={146} height={74} rx={6} className="stand" /><T x={773} y={169}>Security stand</T><T x={773} y={273}>{worker ? `${stopped} account${stopped === 1 ? "" : "s"} stopped` : "desk closed"}</T>
      </>}
      <g className={open ? "ledger" : "ledger shut"}>
        <rect x={lx - 58} y={ly - 52} width={116} height={104} rx={8} />
        <rect x={lx - 58} y={ly - 52} width={116} height={24} rx={8} className="roof" />
        <T x={lx} y={ly + 4} big>Ledger</T>
        <T x={lx} y={ly + 24}>{open ? "open" : "closed"}</T>
      </g>
      <g transform={tall ? `translate(${lx - 20} ${ly + 62})` : `translate(${lx - 66} ${ly + 22})`}>
        <g className={open ? "barrier" : "barrier down"}><rect x={-3} y={-46} width={6} height={48} rx={3} /><rect x={-3} y={-36} width={6} height={9} fill="#fff" /><rect x={-3} y={-18} width={6} height={9} fill="#fff" /></g>
        <circle r={6} fill="var(--ink)" />
      </g>
      {!open && <g className="notice" transform={tall ? "translate(292 420)" : `translate(${lx - 142} ${ly - 74})`}><rect x={-88} y={-21} width={176} height={40} rx={6} /><T x={0} y={5} big>{waiting ? `${waiting} waiting` : "Clients retrying"}</T></g>}
    </svg>
  );
}

const Hall = ({ x, y, w, h }: { x: number; y: number; w: number; h: number }) => (
  <g className="hall"><rect x={x} y={y} width={w} height={h} rx={9} /><rect x={x + 7} y={y + 7} width={w - 14} height={h - 14} rx={5} /></g>
);
