// App.tsx - the shell: the runway along the top, the first page, and the five places to go.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Airfield, names } from "./Airfield";
import { Break, finished, type Run } from "./Break";
import { DEMO, useFeed, type Payment } from "./feed";
import { Follow } from "./Follow";
import { Home, Passport, STAMPS } from "./Home";
import { Prove } from "./Prove";
import { Security } from "./Security";
import { Icon, clock } from "./ui";
import { Board, Gauges, Pass } from "./Watch";

// The six stops along the runway. `ask` is the question the place answers, for people who have never seen a bank from inside.
const PLACES: { id: string; label: string; title: string; ask: string }[] = [
  { id: "home", label: "Start", title: "", ask: "" },
  { id: "watch", label: "Watch", title: "The bank, live", ask: "Each plane is one payment, and each row on the board is the same payment in words. Click a plane or a row to see its boarding pass." },
  { id: "break", label: "Break", title: "Make it lose a rupee", ask: "Start a disaster with one click. The planes show what happens to the money, then the page explains what the bank did." },
  { id: "follow", label: "Follow", title: "One payment, step by step", ask: "See where the money was at every moment, with the lines the bank wrote in its books." },
  { id: "security", label: "Security", title: "Who was stopped, and why", ask: "Thieves move stolen money through other people’s accounts. This desk looks for that pattern and closes the gate." },
  { id: "prove", label: "Prove", title: "Is any money missing?", ask: "Add up all money that went out and all money that came in. If the two differ by even one paisa, something was lost." },
];
const here = () => Math.max(0, PLACES.findIndex((p) => p.id === location.hash.slice(1)));

/** The page number, from the address bar. Going right slides left, going back slides right. */
function usePlace() {
  const [place, setPlace] = useState(here), now = useRef(place);
  useEffect(() => {
    const move = () => {
      const next = here(), root = document.documentElement;
      if (next === now.current) return;
      root.dataset.way = next > now.current ? "on" : "back";
      now.current = next;
      const go = () => { flushSync(() => setPlace(next)); scrollTo(0, 0); };
      if (document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) document.startViewTransition(go).ready.catch(() => {}); else go(); // A hidden tab skips the slide: that is fine.
    };
    addEventListener("hashchange", move);
    return () => removeEventListener("hashchange", move);
  }, []);
  return PLACES[place]!.id;
}

/** The runway along the top. Each place is a taxiway sign; the plane taxis to the one you choose. Black with yellow letters means "you are here", as on real airports. */
function Runway({ place, paused, setPaused }: { place: string; paused: boolean; setPaused: (p: boolean) => void }) {
  const bar = useRef<HTMLElement>(null), plane = useRef<HTMLSpanElement>(null), was = useRef(0);
  useLayoutEffect(() => {
    const park = () => {
      const sign = bar.current!.querySelector<HTMLElement>("[aria-current]")!, x = sign.offsetLeft + sign.offsetWidth / 2;
      if (Math.abs(x - was.current) > 1) plane.current!.dataset.way = x > was.current ? "right" : "left";
      was.current = x;
      plane.current!.style.transform = `translateX(${x}px)`;
    };
    park();
    document.fonts.ready.then(park); // The signs change width when the font arrives.
    addEventListener("resize", park);
    return () => removeEventListener("resize", park);
  }, [place]);
  return (
    <header className="runway">
      <a className="logo" href="#home" aria-label="Hawk X3, start page">HAWK<b>X3</b></a>
      <nav ref={bar} aria-label="Places">
        {PLACES.map((p, i) => <a key={p.id} href={`#${p.id}`} aria-current={p.id === place ? "page" : undefined} style={{ animationDelay: `${150 + i * 90}ms` }}>{p.label}</a>)}
        <span className="taxi" ref={plane} data-way="right" aria-hidden="true"><Icon name="plane" size={40} /></span>
      </nav>
      <button className="motion" aria-label={paused ? "Resume motion" : "Pause motion"} aria-pressed={paused} onClick={() => setPaused(!paused)}><Icon name={paused ? "play" : "pause"} /></button>
    </header>
  );
}

export function App() {
  const { source, setSource, frame, online, player, act } = useFeed();
  const place = usePlace();
  const [selected, setSelected] = useState<string | null>(null);
  const [paused, setPaused] = useState(false);
  const [run, setRun] = useState<Run | null>(null);
  const [got, setGot] = useState<string[]>(() => { try { return JSON.parse(localStorage.getItem("hawk-stamps") ?? "[]"); } catch { return []; } });
  const [fresh, setFresh] = useState<string | null>(null);
  const seen = useRef({ source, all: new Map<string, Payment>() });

  // Remember more payments than one frame carries, so the board's filters and old passes keep working.
  if (seen.current.source !== source) seen.current = { source, all: new Map() };
  const all = seen.current.all;
  if (frame) {
    for (const p of [...frame.latest].reverse()) { all.delete(p.id); all.set(p.id, p); }
    if (all.size > 500) for (const id of [...all.keys()].slice(0, 100)) if (id !== selected) all.delete(id);
    for (const [id, name] of Object.entries(frame.names)) names.set(id, name);
  }
  const history = [...all.values()].sort((a, b) => (b.changed ?? b.at) - (a.changed ?? a.at));
  const payment = (selected && all.get(selected)) || history[0] || null;
  useEffect(() => { if (!selected && history[0]) setSelected(history[0].id); }, [selected, history.length]);
  const select = useCallback((id: string) => {
    setSelected(id);
    // The pass must be on the screen after a click on a plane or a row. "nearest" does nothing when it already is.
    document.getElementById("pass")?.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "nearest" });
  }, []);

  // Stamps: each is given once and remembered in this browser only.
  const earn = useCallback((id: string) => setGot((g) => {
    if (g.includes(id)) return g;
    const next = [...g, id];
    try { localStorage.setItem("hawk-stamps", JSON.stringify(next)); } catch { /* Private window: the stamps last until the page closes. */ }
    setFresh(id);
    return next;
  }), []);
  const over = !!run && !!frame && finished(frame, run);
  useEffect(() => {
    if (!over || !run) return;
    if (run.kinds.includes("kill-ledger")) earn("crash");
    if (run.kinds.includes("same-100")) earn("double");
    if (run.kinds.includes("bad-network")) earn("silent");
    if (run.kinds.includes("attack") && frame!.alerts.some((a) => a.blocked)) earn("thief");
  }, [over]);
  useEffect(() => { if (!fresh) return; const timer = setTimeout(() => setFresh(null), 4200); return () => clearTimeout(timer); }, [fresh]);

  const real = source === "live", readOnly = source === "tape", news = frame?.events.at(-1), page = PLACES.find((p) => p.id === place)!;
  const change = (s: "model" | "tape") => { setSelected(null); setRun(null); setSource(s); };
  const stamp = STAMPS.find((s) => s.id === fresh);

  return (
    <div className={paused ? "app paused" : "app"}>
      <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById("main")?.focus(); }}>Skip to the content</a>
      <Runway place={place} paused={paused} setPaused={setPaused} />
      <main id="main" tabIndex={-1} className={place === "home" ? "home" : ""}>
        {place === "home" ? <Home frame={frame} got={got} /> : <>
          <div className="intro">
            <div><h1>{page.title}</h1><p>{page.ask}</p></div>
            <div className="where">
              {DEMO ? <div className="sources" role="group" aria-label="What you are looking at">
                <button aria-pressed={source === "model"} onClick={() => change("model")}>Bank in your browser</button>
                <button aria-pressed={source === "tape"} onClick={() => change("tape")}>Recording of the real one</button>
              </div> : <strong>The real bank, on this laptop</strong>}
              <p>{!online ? "Connection lost. Trying again." : source === "model" ? "A small simulated bank. You can break it." : source === "tape" ? "One real run from December 2026." : "Simulated customers and money."}</p>
              {player && player.frames > 0 && <div className="player"><button className="plain" onClick={player.toggle}><Icon name={player.playing ? "pause" : "play"} />{player.playing ? "Pause" : "Play"}</button><input type="range" aria-label="Position in the recording" min={0} max={player.frames - 1} value={player.position} onChange={(e) => player.seek(+e.target.value)} style={{ "--at": `${(player.position / Math.max(1, player.frames - 1)) * 100}%` } as React.CSSProperties} /></div>}
            </div>
          </div>
          {!frame ? <div className="opening"><h2>{online ? "Opening the airport" : "The bank is not running"}</h2><p>{online ? "The first payments are on their way." : DEMO ? "The recording could not be loaded. Reload the page to try again." : <>Start it with <code>uv run --group risk hawk live</code>. This page connects by itself.</>}</p></div> : <>
            {(place === "watch" || place === "break") && <>
              <Airfield key={source} frame={frame} selected={payment?.id ?? null} onSelect={(id) => { select(id); if (place === "break") location.hash = "follow"; }} paused={paused} />
              <div className="announce">
                <p key={news ? news.at + news.text : ""} className={news?.kind}>{news && <><time>{clock(news.at)}</time><span>{news.text}</span></>}</p>
                {place === "watch" && <a className="go" href="#break"><Icon name="bolt" />Break something</a>}
              </div>
            </>}
            <div className="content">
              {place === "watch" && <><div className="watch-page"><Pass frame={frame} payment={payment} act={act} onFollow={() => { location.hash = "follow"; }} /><Board key={source} frame={frame} history={history} selected={payment?.id ?? null} onSelect={select} /></div><Gauges frame={frame} act={act} readOnly={readOnly} /></>}
              {place === "break" && <><Break frame={frame} act={act} real={real} readOnly={readOnly} run={run} setRun={setRun} /><Passport got={got} /></>}
              {place === "follow" && <Follow frame={frame} payment={payment} history={history} act={act} onSelect={select} earn={earn} />}
              {place === "security" && <Security frame={frame} act={act} readOnly={readOnly} real={real || readOnly} moving={!paused} />}
              {place === "prove" && <Prove frame={frame} act={act} readOnly={readOnly} real={real || readOnly} earn={earn} />}
            </div>
          </>}
        </>}
      </main>
      <div role="status">{stamp && <p className="new-stamp"><Icon name={stamp.icon} size={34} /><span><b>{stamp.name}</b>New stamp in your passport</span></p>}</div>
      <footer><p>{source === "model" ? "All customers and payments here are invented. This page runs a simplified copy of the project in your browser." : source === "tape" ? "All customers and payments here are invented. This is a recording of the full project running on a laptop." : "All customers and payments here are invented. They run through the full project on this computer."}</p></footer>
    </div>
  );
}
