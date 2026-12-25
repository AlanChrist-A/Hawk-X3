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
import { Icon, clock, glide } from "./ui";
import { Board, Gauges, Pass } from "./Watch";

// The six stops along the runway. `ask` is the question the place answers, for people who have never seen a bank from inside.
const PLACES: { id: string; label: string; title: string; ask: string }[] = [
  { id: "home", label: "Start", title: "", ask: "" },
  {
    id: "watch",
    label: "Watch",
    title: "The bank, live",
    ask: "Each plane is one payment, and each row on the board is the same payment in words. Click a plane or a row to see its boarding pass.",
  },
  {
    id: "break",
    label: "Break",
    title: "Make it lose a rupee",
    ask: "Start a disaster with one click. The planes show what happens to the money, then the page explains what the bank did.",
  },
  {
    id: "follow",
    label: "Follow",
    title: "One payment, step by step",
    ask: "See where the money was at every moment, with the lines the bank wrote in its books.",
  },
  {
    id: "security",
    label: "Security",
    title: "Who was stopped, and why",
    ask: "Thieves move stolen money through other people’s accounts. This desk looks for that pattern and closes the gate.",
  },
  {
    id: "prove",
    label: "Prove",
    title: "Is any money missing?",
    ask: "Add up all money that went out and all money that came in. If the two differ by even one paisa, something was lost.",
  },
];
// Which place does the address (#watch) mean? Unknown or empty = 0, the start page.
const here = () =>
  Math.max(
    0,
    PLACES.findIndex((p) => p.id === location.hash.slice(1)),
  );

// What the browser tells us before it moves in its history. "traverse" = the visitor pressed back or forward.
type Travel = EventTarget & {
  addEventListener(type: "navigate", f: (e: Event & { navigationType: string }) => void): void;
};

/**
 * Where we are, from the address bar. Two answers on purpose:
 *   sign  = the place that was chosen. The runway uses it at once, so the plane leaves immediately.
 *   place = the page that is drawn. It follows two pictures later.
 * CAREFUL: building a page can keep a slow laptop busy for half a second. A plane that is already moving is
 * moved by the graphics chip and stays smooth meanwhile. Started together, the plane would freeze and then jump.
 */
function usePlace() {
  const [sign, setSign] = useState(here),
    [place, setPlace] = useState(sign);
  // now = the place we are at, readable inside the listeners below.
  const now = useRef(sign);
  useEffect(() => {
    // wait = the ticket for the next picture. spots = how far down each place was when we left it.
    let wait = 0,
      back = false;
    const spots = new Map<number, number>();
    // Older browsers do not have `navigation`. Then the back button simply shows the top of the page.
    const nav = (window as { navigation?: Travel }).navigation;
    const travel = (e: Event & { navigationType: string }) => {
      spots.set(now.current, scrollY);
      back = e.navigationType === "traverse";
    };
    // Runs when the address changes: a click on a sign, or the browser's back button.
    const move = () => {
      const next = here(),
        on = next > now.current;
      // Same place: nothing to do.
      if (next === now.current) return;
      now.current = next;
      setSign(next); // First the sign and the plane...
      cancelAnimationFrame(wait); // (A faster second click replaces the first one.)
      // ...then, when the browser has shown the plane moving, the page.
      wait = requestAnimationFrame(() => {
        wait = requestAnimationFrame(() => {
          // flushSync: draw the new page right now, because the next line needs its real height.
          flushSync(() => setPlace(next));
          // A click starts at the top. Back and forward return to the spot where the visitor was.
          scrollTo(0, back ? (spots.get(next) ?? 0) : 0);
          // The new page slides in from the side you are going to.
          if (!matchMedia("(prefers-reduced-motion: reduce)").matches)
            document.getElementById("main")!.animate(
              [
                { opacity: 0, transform: `translateX(${on ? 48 : -48}px)` },
                { opacity: 1, transform: "none" },
              ],
              { duration: 420, easing: "cubic-bezier(0.16, 1, 0.3, 1)" },
            );
        });
      });
    };
    nav?.addEventListener("navigate", travel);
    addEventListener("hashchange", move);
    // Stop listening when the page is taken away.
    return () => {
      cancelAnimationFrame(wait);
      nav?.removeEventListener("navigate", travel as EventListener);
      removeEventListener("hashchange", move);
    };
  }, []);
  // The name in the browser tab and in the history list.
  useEffect(() => {
    document.title = sign ? `${PLACES[sign]!.label} · Hawk X3` : "Hawk X3: break a bank, count every rupee";
  }, [sign]);
  // The ! says: this index always exists.
  return { sign: PLACES[sign]!.id, place: PLACES[place]!.id };
}

// A click on the name or on the sign of the page you are already on: the address does not change, so the
// browser does nothing by itself. People expect to go back to the top.
const toTop = (id: string) => {
  if (PLACES[here()]!.id === id)
    scrollTo({ top: 0, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
};

/** The runway along the top. Each place is a taxiway sign; the plane taxis to the one you choose. Black with yellow letters means "you are here", as on real airports. */
function Runway({ place, paused, setPaused }: { place: string; paused: boolean; setPaused: (p: boolean) => void }) {
  // bar and plane point at the real elements; was = where the plane stood before.
  const bar = useRef<HTMLElement>(null),
    plane = useRef<HTMLSpanElement>(null),
    was = useRef(0);
  // useLayoutEffect runs before the browser paints, so nobody sees the plane in the wrong place.
  useLayoutEffect(() => {
    const park = () => {
      // The sign of the current page, and its middle.
      const sign = bar.current!.querySelector<HTMLElement>("[aria-current]")!,
        x = sign.offsetLeft + sign.offsetWidth / 2;
      // Turn the plane's nose to the side it will go.
      if (Math.abs(x - was.current) > 1) plane.current!.dataset.way = x > was.current ? "right" : "left";
      was.current = x;
      // Moving with transform is cheap: the browser does not have to lay out the page again.
      plane.current!.style.transform = `translateX(${x}px)`;
    };
    park();
    document.fonts.ready.then(park); // The signs change width when the font arrives.
    addEventListener("resize", park);
    return () => removeEventListener("resize", park);
  }, [place]);
  // The bar at the top: name, six signs, plane, pause button.
  return (
    <header className="runway">
      <a className="logo" href="#home" aria-label="Hawk X3, start page" onClick={() => toTop("home")}>
        HAWK<b>X3</b>
      </a>
      <nav ref={bar} aria-label="Places">
        {PLACES.map((p, i) => (
          <a
            key={p.id}
            // A plain link with #. That is why back, forward and bookmarks work.
            href={`#${p.id}`}
            onClick={() => toTop(p.id)}
            aria-current={p.id === place ? "page" : undefined}
            style={{ animationDelay: `${150 + i * 90}ms` }}
          >
            {p.label}
          </a>
        ))}
        <span className="taxi" ref={plane} data-way="right" aria-hidden="true">
          <Icon name="plane" size={40} />
        </span>
      </nav>
      <button
        className="motion"
        aria-label={paused ? "Resume motion" : "Pause motion"}
        aria-pressed={paused}
        onClick={() => setPaused(!paused)}
      >
        <Icon name={paused ? "play" : "pause"} />
      </button>
    </header>
  );
}

// The whole page. It holds everything that more than one place needs to know.
export function App() {
  // Where the data comes from, the newest frame, and what the buttons do.
  const { source, setSource, frame, online, player, act } = useFeed();
  const { sign, place } = usePlace();
  // The payment the visitor clicked on.
  const [selected, setSelected] = useState<string | null>(null);
  // The pause button at the top.
  const [paused, setPaused] = useState(false);
  // The simulation started last, so we can show what changed since then.
  const [run, setRun] = useState<Run | null>(null);
  // Stamps earned earlier, read from this browser's storage.
  const [got, setGot] = useState<string[]>(() => {
    // localStorage can be blocked in private windows. Then start with none.
    try {
      return JSON.parse(localStorage.getItem("hawk-stamps") ?? "[]");
    } catch {
      return [];
    }
  });
  // A stamp earned just now: shown for a few seconds.
  const [fresh, setFresh] = useState<string | null>(null);
  // Payments seen so far. A ref, because adding one should not redraw the page by itself.
  const seen = useRef({ source, all: new Map<string, Payment>() });

  // Remember more payments than one frame carries, so the board's filters and old passes keep working.
  // Another source = another bank: forget the old payments.
  if (seen.current.source !== source) seen.current = { source, all: new Map() };
  const all = seen.current.all;
  if (frame) {
    // Oldest first; delete and set again moves a payment to the end of the Map.
    for (const p of [...frame.latest].reverse()) {
      all.delete(p.id);
      all.set(p.id, p);
    }
    // Never more than 500, but never throw away the one the visitor is looking at.
    if (all.size > 500) for (const id of [...all.keys()].slice(0, 100)) if (id !== selected) all.delete(id);
    // Remember the names for the airfield.
    for (const [id, name] of Object.entries(frame.names)) names.set(id, name);
  }
  // Newest change first.
  const history = [...all.values()].sort((a, b) => (b.changed ?? b.at) - (a.changed ?? a.at));
  // The chosen payment, otherwise the newest one.
  const payment = (selected && all.get(selected)) || history[0] || null;
  // As soon as there is a payment, choose it and keep it. Otherwise the pass would change every second.
  useEffect(() => {
    if (!selected && history[0]) setSelected(history[0].id);
  }, [selected, history.length]);
  // useCallback keeps the same function between redraws.
  const select = useCallback((id: string) => {
    setSelected(id);
    // Show what the click changed: the journey on Follow, the pass on Watch.
    if (here() === PLACES.findIndex((p) => p.id === "follow")) glide(".journey");
    else glide("#pass", "nearest");
  }, []);

  // Stamps: each is given once and remembered in this browser only.
  const earn = useCallback(
    (id: string) =>
      setGot((g) => {
        // Already earned: give the same list back, so React does nothing.
        if (g.includes(id)) return g;
        const next = [...g, id];
        try {
          localStorage.setItem("hawk-stamps", JSON.stringify(next));
        } catch {
          /* Private window: the stamps last until the page closes. */
        }
        setFresh(id);
        return next;
      }),
    [],
  );
  // Is the last simulation finished?
  const over = !!run && !!frame && finished(frame, run);
  // Give the stamps for what the visitor just did.
  useEffect(() => {
    if (!over || !run) return;
    if (run.kinds.includes("kill-ledger")) earn("crash");
    if (run.kinds.includes("same-100")) earn("double");
    if (run.kinds.includes("bad-network")) earn("silent");
    // This one only counts if a mule was really stopped.
    if (run.kinds.includes("attack") && frame!.alerts.some((a) => a.blocked)) earn("thief");
  }, [over]);
  // Hide the "new stamp" note after 4.2 seconds.
  useEffect(() => {
    if (!fresh) return;
    const timer = setTimeout(() => setFresh(null), 4200);
    return () => clearTimeout(timer);
  }, [fresh]);

  // Short names for the questions asked below.
  const real = source === "live",
    readOnly = source === "tape",
    news = frame?.events.at(-1),
    page = PLACES.find((p) => p.id === place)!;
  // Switch between the browser bank and the recording. Start fresh.
  const change = (s: "model" | "tape") => {
    setSelected(null);
    setRun(null);
    setSource(s);
  };
  const stamp = STAMPS.find((s) => s.id === fresh);

  // The moving airfield and the news line under it, for Watch and Break.
  const field = frame && (
    <>
      <Airfield
        key={source}
        frame={frame}
        selected={payment?.id ?? null}
        onSelect={(id) => {
          select(id);
          // On Break the pass is not on the page, so go to Follow.
          if (place === "break") location.hash = "follow";
        }}
        paused={paused}
      />
      {/* The newest news line. A new key makes React build it again, so it slides in. */}
      <div className="announce">
        <p key={news ? news.at + news.text : ""} className={news?.kind}>
          {news && (
            <>
              <time>{clock(news.at)}</time>
              <span>{news.text}</span>
            </>
          )}
        </p>
        {place === "watch" && (
          <a className="go" href="#break">
            <Icon name="bolt" />
            Break something
          </a>
        )}
        {/* On Break the result is below the airfield, often outside the screen. This button shows the way. */}
        {place === "break" && over && (
          <button className="go" onClick={() => glide(".result")}>
            See what happened
          </button>
        )}
      </div>
    </>
  );

  // From here on: what is on the page.
  return (
    <div className={paused ? "app paused" : "app"}>
      {/* For keyboard users: jump over the menu. Visible only when it has the focus. */}
      <a
        className="skip"
        href="#main"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("main")?.focus();
        }}
      >
        Skip to the content
      </a>
      {/* The runway with the signs. */}
      <Runway place={sign} paused={paused} setPaused={setPaused} />
      <main id="main" tabIndex={-1} className={place === "home" ? "home" : ""}>
        {place === "home" ? (
          <Home frame={frame} got={got} />
        ) : (
          // Every place except the start page has a title, a question and the source at the top.
          <>
            <div className="intro">
              <div>
                <h1>{page.title}</h1>
                <p>{page.ask}</p>
              </div>
              {/* Which bank are you looking at? The page must always say so honestly. */}
              <div className="where">
                {DEMO ? (
                  <div className="sources" role="group" aria-label="What you are looking at">
                    <button aria-pressed={source === "model"} onClick={() => change("model")}>
                      Bank in your browser
                    </button>
                    <button aria-pressed={source === "tape"} onClick={() => change("tape")}>
                      Recording of the real one
                    </button>
                  </div>
                ) : (
                  <strong>The real bank, on this laptop</strong>
                )}
                <p>
                  {!online
                    ? "Connection lost. Trying again."
                    : source === "model"
                      ? "A small simulated bank. You can break it."
                      : source === "tape"
                        ? "One real run from December 2026."
                        : "Simulated customers and money."}
                </p>
                {/* The play bar, only for the recording. */}
                {player && player.frames > 0 && (
                  <div className="player">
                    <button className="plain" onClick={player.toggle}>
                      <Icon name={player.playing ? "pause" : "play"} />
                      {player.playing ? "Pause" : "Play"}
                    </button>
                    <input
                      type="range"
                      aria-label="Position in the recording"
                      min={0}
                      max={player.frames - 1}
                      value={player.position}
                      onChange={(e) => player.seek(+e.target.value)}
                      style={
                        {
                          "--at": `${(player.position / Math.max(1, player.frames - 1)) * 100}%`,
                        } as React.CSSProperties
                      }
                    />
                  </div>
                )}
              </div>
            </div>
            {/* No data yet: say what is happening and what to do. */}
            {!frame ? (
              <div className="opening">
                <h2>{online ? "Opening the airport" : "The bank is not running"}</h2>
                <p>
                  {online ? (
                    "The first payments are on their way."
                  ) : DEMO ? (
                    "The recording could not be loaded. Reload the page to try again."
                  ) : (
                    <>
                      Start it with <code>uv run --group risk hawk live</code>. This page connects by itself.
                    </>
                  )}
                </p>
              </div>
            ) : (
              <>
                {place === "watch" && field}
                {place === "break" && (
                  // Break: choose a disaster, watch it on the airfield, read the result. The stamps are at the end.
                  <Break frame={frame} act={act} real={real} readOnly={readOnly} run={run} setRun={setRun}>
                    {field}
                  </Break>
                )}
                {/* The content of each place. */}
                <div className="content">
                  {place === "watch" && (
                    <>
                      <div className="watch-page">
                        <Pass
                          frame={frame}
                          payment={payment}
                          act={act}
                          onFollow={() => {
                            location.hash = "follow";
                          }}
                        />
                        <Board
                          key={source}
                          frame={frame}
                          history={history}
                          selected={payment?.id ?? null}
                          onSelect={select}
                        />
                      </div>
                      <Gauges frame={frame} act={act} readOnly={readOnly} />
                    </>
                  )}
                  {/* Break: the stamps you can earn here. */}
                  {place === "break" && <Passport got={got} />}
                  {/* Follow: one payment, step by step. */}
                  {place === "follow" && (
                    <Follow
                      frame={frame}
                      payment={payment}
                      history={history}
                      act={act}
                      onSelect={select}
                      earn={earn}
                      moving={!paused}
                    />
                  )}
                  {/* Security: who was stopped. */}
                  {place === "security" && (
                    <Security frame={frame} act={act} readOnly={readOnly} real={real || readOnly} moving={!paused} />
                  )}
                  {/* Prove: the final check. */}
                  {place === "prove" && (
                    <Prove frame={frame} act={act} readOnly={readOnly} real={real || readOnly} earn={earn} />
                  )}
                </div>
              </>
            )}
          </>
        )}
      </main>
      {/* role="status": a screen reader reads a new stamp aloud. */}
      <div role="status">
        {stamp && (
          <p className="new-stamp">
            <Icon name={stamp.icon} size={34} />
            <span>
              <b>{stamp.name}</b>New stamp in your passport
            </span>
          </p>
        )}
      </div>
      {/* The last line says plainly what is real and what is not. */}
      <footer>
        <p>
          {source === "model"
            ? "All customers and payments here are invented. This page runs a simplified copy of the project in your browser."
            : source === "tape"
              ? "All customers and payments here are invented. This is a recording of the full project running on a laptop."
              : "All customers and payments here are invented. They run through the full project on this computer."}
        </p>
      </footer>
    </div>
  );
}
