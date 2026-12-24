// Story.tsx - the first page: scroll down and fly with one payment through the whole bank.
//
// How it works:
//   - The picture (Stage) stays fixed behind the text. It is a long map; scrolling moves the camera up along it.
//   - One number, t, drives everything: t = 3.5 means "half way through chapter 3". Scrolling back plays it backwards.
//   - at(t, [[when, value], ...]) gives a value for every t, with a soft start and stop between two marks.
// CHANGE ME: the text is in CHAPTERS. The movements are the lists of marks in Stage.
import { memo, useEffect, useRef, useState, type ReactNode } from "react";
import { Icon, useStill } from "./ui";

const TALL = 1.5; // One chapter = one and a half screens of scrolling. CAREFUL: .chapter in style.css has the same height.
// Keep a number between a and b.
const clamp = (v: number, a = 0, b = 1) => Math.min(b, Math.max(a, v));
// The animation helper. marks = "at this moment, this value". In between it moves softly.
const at = (t: number, marks: [number, number][]) => {
  // Before the first mark: the first value.
  if (t <= marks[0]![0]) return marks[0]![1];
  // Find the two marks that t lies between.
  for (let i = 1; i < marks.length; i++) {
    const [b, vb] = marks[i]!,
      [a, va] = marks[i - 1]!;
    if (t <= b) {
      // k = how far we are between them, from 0 to 1.
      const k = clamp((t - a) / (b - a));
      // k*k*(3-2k) is the "smoothstep" curve: slow start, slow end.
      return va + (vb - va) * k * k * (3 - 2 * k);
    }
  }
  // After the last mark: the last value.
  return marks[marks.length - 1]![1];
};

const Y = { ledger: -3400, hold: -4800, thief: -6200, land: -7600 }; // Where each place lies on the map. Up is minus.
// The plane seen from above, as an SVG path. Its nose points up.
const PLANE =
  "M0 -52 C6 -52 9 -42 9 -30 L9 -12 L46 12 L46 24 L9 12 L9 34 L22 44 L22 52 L0 46 L-22 52 L-22 44 L-9 34 L-9 12 L-46 24 L-46 12 L-9 -12 L-9 -30 C-9 -42 -6 -52 0 -52 Z";

/** Where the plane is at time t. */
function where(t: number): [number, number] {
  // In the holding pattern the plane flies two full circles.
  const R = 190,
    turns =
      at(t, [
        [4.8, 0],
        [5.45, 2],
      ]) *
      Math.PI *
      2;
  // During those circles, the position comes from cos and sin.
  if (t > 4.8 && t < 5.45) return [R * Math.cos(turns), Y.hold - R * Math.sin(turns)];
  // Otherwise: first the sideways marks, then the marks along the map.
  return [
    at(t, [
      [4.45, 0],
      [4.8, R],
      [6, R],
      [6.2, 0],
    ]),
    at(t, [
      [0.12, 0],
      [1, -1300],
      [1.5, -1500],
      [2, -2200],
      [2.5, -2450],
      [2.9, Y.ledger + 235],
      [4.2, Y.ledger + 235],
      [4.5, Y.ledger - 420],
      [4.8, Y.hold],
      [5.45, Y.hold],
      [5.7, Y.hold - 900],
      [6.5, Y.land + 900],
      [7.2, Y.land + 60],
      [8, Y.land],
    ]),
  ];
}

// A runway: tarmac, white edges, centre line, threshold stripes, a painted word and lamps.
const Runway = ({ from, to, word }: { from: number; to: number; word: string }) => (
  // `from` is the lower end.
  // First the tarmac itself, then everything painted on it.
  <g>
    <rect x={-330} y={to} width={660} height={from - to} fill="var(--tarmac)" />
    {[-306, 300].map((x) => (
      <rect key={x} x={x} y={to} width={6} height={from - to} fill="#fff" />
    ))}
    {/* The dashed line in the middle. */}
    {Array.from({ length: Math.floor((from - to - 680) / 130) + 1 }, (_, i) => (
      <rect key={i} x={-5} y={from - 560 - i * 130} width={10} height={70} fill="#fff" />
    ))}
    {/* The thick stripes at both ends. */}
    {[-255, -205, -155, -105, 75, 125, 175, 225].map((x) => (
      <g key={x} fill="#fff">
        <rect x={x} y={from - 110} width={30} height={90} />
        <rect x={x} y={to + 20} width={30} height={90} />
      </g>
    ))}
    <text x={0} y={from - 990} className="painted">
      {word}
    </text>
    {/* The lamps along the edges. */}
    {Array.from({ length: Math.floor((from - to) / 90) }, (_, i) => (
      <g key={i} fill="var(--sign)">
        <circle cx={-342} cy={from - i * 90} r={5} />
        <circle cx={342} cy={from - i * 90} r={5} />
      </g>
    ))}
  </g>
);

/** Everything on the map that never moves. memo: it is drawn once, however much the visitor scrolls. */
const Land = memo(() => (
  <g>
    {/* Stripes of mown grass. */}
    {Array.from({ length: 26 }, (_, i) => (
      <rect key={i} x={-2400} y={-9000 + i * 380} width={4800} height={190} fill="var(--mown)" />
    ))}
    {/* The road and the town under the flight. */}
    <path
      d="M-2400 -1700 C-900 -1500 -500 -2300 300 -2200 S1500 -2900 2400 -2700"
      fill="none"
      stroke="#fff"
      strokeWidth={46}
      opacity={0.75}
    />
    <path
      d="M-2400 -4150 C-1200 -4300 -600 -3900 100 -4100 S1300 -4350 2400 -4050"
      fill="none"
      stroke="#b9d3de"
      strokeWidth={120}
    />
    {Array.from({ length: 70 }, (_, i) => {
      // Houses in crooked rows: the same places every time, so no random numbers.
      const x = -1680 + (i % 14) * 235 + ((i * 53) % 70),
        y = -2720 + Math.floor(i / 14) * 300 + ((i * 37) % 90),
        w = 80 + (i % 3) * 26,
        h = 62 + (i % 4) * 16;
      // Leave some places empty, and keep houses away from the runway.
      return i % 5 === 3 || (Math.abs(x) < 420 && y > -1250) ? null : (
        <g key={i}>
          <rect x={x} y={y} width={w} height={h} rx={3} fill="var(--paper)" stroke="var(--ink)" strokeWidth={2} />
          <path d={`M${x} ${y + h / 2} h${w}`} stroke="var(--ink)" strokeWidth={1.5} />
        </g>
      );
    })}
    <Runway from={480} to={-1050} word="X3" />
    <Runway from={Y.land + 420} to={Y.land - 900} word="" />
  </g>
));

// One plane: its shadow first, then the plane. high = 0 on the ground, 1 in the air.
const Aircraft = ({
  x,
  y,
  turn,
  high = 0,
  size = 1,
  fill = "#fff",
  alpha = 1,
}: {
  x: number;
  y: number;
  turn: number;
  high?: number;
  size?: number;
  fill?: string;
  alpha?: number;
}) =>
  alpha <= 0.01 ? null : (
    // The higher the plane, the further its shadow moves away. That is what makes it look high.
    <g opacity={alpha}>
      <path
        d={PLANE}
        transform={`translate(${x + 8 + high * 70} ${y + 12 + high * 110}) rotate(${turn}) scale(${size})`}
        fill="var(--ink)"
        opacity={0.22}
      />
      <path
        d={PLANE}
        transform={`translate(${x} ${y}) rotate(${turn}) scale(${size * (1 + high * 0.18)})`}
        fill={fill}
        stroke="var(--ink)"
        strokeWidth={3}
        strokeLinejoin="round"
      />
    </g>
  );

// The picture for one moment t. It is drawn new for every t, and remembers nothing itself.
function Stage({ t, w, h }: { t: number; w: number; h: number }) {
  // On a wide screen the text is on the left, so the plane stays to the right of it (68% from the left).
  const wide = w > 860,
    anchor = wide ? 0.68 : 0.5,
    shape = w / h; // CAREFUL: 860 is also the phone width in style.css.
  const small = h < 740,
    up = small ? 0.17 : 0.23; // A short phone needs a smaller plane, higher up.
  const focus = wide
    ? 0.55
    : at(t, [
        [0.62, up],
        [0.98, 0.33],
        [7.15, 0.33],
        [7.45, up],
      ]); // How far down the screen the plane sits. Phones have the text below it.
  const full = Math.min(wide ? 250 : small ? 480 : 430, 290 / (anchor * shape)); // 290: the runway's white edge line is at 300, so it always stays off the screen, behind no text.
  // How many map units fit on the screen from top to bottom. Smaller = closer.
  const zoom = at(t, [
    [0.62, full],
    [0.98, 1000],
    [6.9, 1000],
    [7.15, 900],
    [7.45, full],
  ]);
  // Where the camera looks along the map.
  const cam = at(t, [
    [0.2, 0],
    [1, -1300],
    [1.5, -1500],
    [2, -2200],
    [2.5, -2450],
    [2.9, Y.ledger],
    [4.4, Y.ledger],
    [4.85, Y.hold],
    [5.5, Y.hold],
    [5.85, Y.thief],
    [6.5, Y.thief],
    [7, Y.land + 200],
    [8, Y.land],
  ]);
  // Where the plane is now and a tiny moment later. The difference gives the direction of its nose.
  const [x, y] = where(t),
    [nx, ny] = where(t + 0.004),
    turn = Math.hypot(nx - x, ny - y) < 0.4 ? 0 : (Math.atan2(nx - x, y - ny) * 180) / Math.PI;
  // How high it flies.
  const high = at(t, [
    [0.55, 0],
    [1, 1],
    [2.6, 1],
    [2.9, 0.1],
    [4.25, 0.1],
    [4.8, 1],
    [6.7, 1],
    [7.1, 0],
  ]);
  // The power cut: it flickers, stays dark, and comes back.
  const dark = at(t, [
      [3.82, 0],
      [3.84, 0.8],
      [3.86, 0.2],
      [3.9, 0.84],
      [4.14, 0.84],
      [4.18, 0],
    ]),
    dead = t > 3.83 && t < 4.16;
  // How visible the two lines in the book are: written, gone in the power cut, written again.
  const written = Math.min(
    at(t, [
      [2.95, 0],
      [3.1, 1],
    ]),
    at(t, [
      [3.83, 1],
      [3.86, 0],
    ]) +
      at(t, [
        [4.18, 0],
        [4.26, 1],
      ]),
  );
  // The victims' planes arrive, and then the gate closes.
  const swarm = at(t, [
      [5.7, 0],
      [6.18, 1],
    ]),
    shut = at(t, [
      [6.2, 0],
      [6.3, 1],
    ]);
  return (
    <svg
      className="stage"
      // viewBox = which part of the map we see: left, top, width, height.
      viewBox={`${-zoom * shape * anchor} ${cam - zoom * focus} ${zoom * shape} ${zoom}`}
      preserveAspectRatio="none"
      aria-hidden="true"
    >
      <rect x={-4000} y={-10000} width={8000} height={12000} fill="var(--grass)" />
      <Land />
      {/* The ledger: an open book as big as a house. */}
      <g transform={`translate(0 ${Y.ledger})`} className="book">
        <path
          d="M-14 520 V150 M14 520 V150 M-14 -150 V-520 M14 -150 V-520"
          stroke="var(--sign)"
          strokeWidth={4}
          strokeDasharray="20 16"
        />
        <rect
          x={-214}
          y={-140}
          width={428}
          height={280}
          rx={10}
          fill={dead ? "#59606a" : "var(--paper)"}
          stroke="var(--ink)"
          strokeWidth={4}
        />
        <rect
          x={-214}
          y={-140}
          width={428}
          height={44}
          rx={10}
          fill={dead ? "var(--stop)" : "var(--ok)"}
          stroke="var(--ink)"
          strokeWidth={4}
        />
        <text x={0} y={-109} fill="#fff" fontSize={24}>
          {dead ? "NO POWER" : "THE LEDGER"}
        </text>
        <path d="M0 -96 V140 M-214 -52 H214" stroke="var(--ink)" strokeWidth={2.5} />
        <text x={-107} y={-66} fontSize={19}>
          MONEY OUT
        </text>
        <text x={107} y={-66} fontSize={19}>
          MONEY IN
        </text>
        {/* The two lines of the payment. */}
        <g opacity={written}>
          <text x={-107} y={2} fontSize={25}>
            ALAN
          </text>
          <text x={-107} y={60} fontSize={42} fill="var(--stop)">
            −₹500
          </text>
          <text x={107} y={2} fontSize={25}>
            COFFEE SHOP
          </text>
          <text x={107} y={60} fontSize={42} fill="var(--ok)">
            +₹500
          </text>
        </g>
        {/* Four copies of the pass bounce off the book. */}
        {[0, 1, 2, 3].map((i) => {
          // Copies of the same pass are thrown back.
          // Each copy starts a little later than the one before.
          const k = clamp((t - 4.24 - i * 0.03) / 0.2),
            side = i % 2 ? 1 : -1;
          return (
            k > 0 &&
            k < 1 && (
              <g
                key={i}
                opacity={1 - k * k}
                transform={`translate(${side * k * (150 + i * 50)} ${180 - 150 * k + 420 * k * k}) rotate(${side * k * 200})`}
              >
                <rect
                  x={-34}
                  y={-20}
                  width={68}
                  height={40}
                  rx={4}
                  fill="var(--paper)"
                  stroke="var(--ink)"
                  strokeWidth={3}
                />
                <text y={7} fontSize={18} fill="var(--stop)">
                  USED
                </text>
              </g>
            )
          );
        })}
      </g>
      {/* The other bank that does not answer. */}
      <g transform={`translate(0 ${Y.hold})`}>
        <circle r={190} fill="none" stroke="var(--ink)" strokeWidth={3} strokeDasharray="3 14" strokeLinecap="round" />
        <text y={-8} fontSize={40}>
          ₹500
        </text>
        <text y={28} fontSize={20}>
          PARKED SAFELY
        </text>
        <rect
          x={-150}
          y={-330}
          width={300}
          height={96}
          rx={8}
          fill="var(--paper)"
          stroke="var(--ink)"
          strokeWidth={4}
        />
        <text y={-293} fontSize={21}>
          ANOTHER BANK
        </text>
        <text y={-257} fontSize={24} fill={t > 5.36 ? "var(--ok)" : "var(--stop)"}>
          {t > 5.36 ? "GOT IT" : "NO ANSWER"}
        </text>
      </g>
      {/* The thief: eleven people pay one borrowed account. */}
      <g transform={`translate(0 ${Y.thief})`}>
        {Array.from({ length: 11 }, (_, i) => {
          // They come from all sides, but not from the top: that is the way out.
          // a = the direction it comes from, far = how far away it still is.
          const a = (-0.12 + (i / 10) * 1.24) * Math.PI,
            far = 1 - clamp(swarm * 1.5 - (i % 4) * 0.16),
            r = 175 + far * 760;
          return (
            <Aircraft
              key={i}
              x={Math.cos(a) * r}
              y={Math.sin(a) * r * 0.86}
              turn={(a * 180) / Math.PI - 90}
              high={far * 0.7}
              size={0.5}
              alpha={clamp(swarm * 8) * clamp(far * 5 + 0.35)}
            />
          );
        })}
        <rect
          x={-130}
          y={-85}
          width={260}
          height={170}
          rx={10}
          fill={shut > 0.5 ? "var(--stop)" : "var(--paper)"}
          stroke="var(--ink)"
          strokeWidth={4}
        />
        <text y={-38} fontSize={19} fill={shut > 0.5 ? "#fff" : "var(--ink)"}>
          BORROWED ACCOUNT
        </text>
        <text y={18} fontSize={42} fill={shut > 0.5 ? "#fff" : "var(--ink)"}>
          {/* The amount on the account counts up while the planes arrive. */}
          ₹{(Math.round(clamp(swarm * 1.25 - 0.2) * 11) * 6000).toLocaleString("en-IN")}
        </text>
        <text y={58} fontSize={20} fill={shut > 0.5 ? "#fff" : "var(--ink)"}>
          {shut > 0.5 ? "CANNOT LEAVE" : "ARRIVED"}
        </text>
        <path d="M-60 -100 V-330 M60 -100 V-330" stroke="var(--ink)" strokeWidth={3} strokeDasharray="12 10" />
        {/* The barrier swings from open to closed. */}
        <g transform={`translate(-80 -130) rotate(${-78 * (1 - shut)})`}>
          <rect y={-9} width={164} height={18} rx={9} fill="var(--stop)" stroke="var(--ink)" strokeWidth={3} />
          {[28, 74, 120].map((s) => (
            <rect key={s} x={s} y={-8} width={22} height={16} fill="#fff" />
          ))}
        </g>
        <circle cx={-80} cy={-130} r={13} fill="var(--ink)" />
      </g>
      {/* Alan's plane. It is hidden during the thief chapter. */}
      <Aircraft
        x={x}
        y={y}
        turn={turn}
        high={high}
        alpha={at(t, [
          [5.45, 1],
          [5.6, 0],
          [6.6, 0],
          [6.8, 1],
        ])}
        fill={t > 4.18 && t < 5.6 ? "var(--sign)" : "#fff"}
      />
      {/* Clouds are closer to the eye than the ground, so they pass faster. */}
      {[
        [-620, -1500],
        [420, -1750],
        [-300, -2300],
        [700, -2500],
        [-760, -4600],
        [560, -5100],
        [-560, -6900],
      ].map(([cx, cy], i) => (
        <g key={i} fill="#fff" opacity={0.72} transform={`translate(${cx} ${cy! + (cy! - cam) * 0.7})`}>
          <rect x={-150} y={-30} width={300} height={62} rx={31} />
          <rect x={-80} y={-68} width={150} height={90} rx={45} />
        </g>
      ))}
      {/* The darkness of the power cut lies over everything... */}
      {dark > 0 && <rect x={-4000} y={-10000} width={8000} height={12000} fill="#0b0d10" opacity={dark} />}
      {/* ...except the red sign. */}
      {dead && (
        <g className="book" transform={`translate(0 ${Y.ledger})`}>
          <rect x={-100} y={-128} width={200} height={40} rx={6} fill="var(--stop)" />
          <text x={0} y={-100} fill="#fff" fontSize={24}>
            NO POWER
          </text>
        </g>
      )}
    </svg>
  );
}

// The yellow box with the idea from finance.
const Idea = ({ word, children }: { word: string; children: ReactNode }) => (
  <p className="idea">
    <b>{word}</b>
    {children}
  </p>
);

// Connects the scroll position with the picture.
export function Story({ pass }: { pass: ReactNode }) {
  const box = useRef<HTMLDivElement>(null),
    still = useStill();
  // What Stage needs: the moment and the size of the window.
  const [view, setView] = useState({ t: 0, w: innerWidth, h: innerHeight });
  useEffect(() => {
    // now = the moment shown, last = the time of the last picture.
    let raf = 0,
      last = 0,
      now = -1;
    // How far has the visitor scrolled, counted in chapters?
    const goal = () => {
      const g = clamp(-box.current!.getBoundingClientRect().top / (innerHeight * TALL), 0, 8);
      // With less motion, show one still picture per chapter instead of flying.
      return still ? Math.min(8, Math.floor(g + 0.3) + (g < 0.7 ? 0 : 0.25)) : g;
    };
    // One picture.
    const tick = (ms: number) => {
      const g = goal(),
        dt = Math.max(0, ms - last) / 1000;
      last = ms;
      now = now < 0 || still ? g : now + (g - now) * (1 - Math.exp(-dt * 9)); // Follows the scroll wheel softly, always from where it is.
      // Arrived: stop asking for new pictures. An idle page then costs nothing.
      const done = Math.abs(g - now) < 0.0005;
      setView({ t: done ? g : now, w: innerWidth, h: innerHeight });
      raf = done ? 0 : requestAnimationFrame(tick);
    };
    // Scrolling wakes the loop up again.
    const wake = () => {
      if (!raf) {
        last = performance.now();
        raf = requestAnimationFrame(tick);
      }
    };
    wake();
    // passive: we promise not to block scrolling, so it stays smooth.
    addEventListener("scroll", wake, { passive: true });
    addEventListener("resize", wake);
    return () => {
      cancelAnimationFrame(raf);
      removeEventListener("scroll", wake);
      removeEventListener("resize", wake);
    };
  }, [still]);

  return (
    <div className="story" ref={box}>
      {/* The picture stays in place behind the text. */}
      <div className="behind">
        <Stage {...view} />
      </div>
      {/* The text scrolls over it. One section = one chapter. */}
      <div className="chapters">
        <section className="chapter hero">
          <div>
            <h1>Crash this bank. It won’t lose a rupee.</h1>
            <p>
              Hawk X3 is a practice bank you are allowed to break. Every plane is a payment. Pull the plug, let a thief
              in, lose the messages. Then count the money.
            </p>
            <p className="buttons">
              <a className="go" href="#break">
                <Icon name="bolt" />
                Try to break it
              </a>
              <button
                className="ghost"
                onClick={() =>
                  document.getElementById("chapter-1")!.scrollIntoView({ behavior: still ? "auto" : "smooth" })
                }
              >
                See how it works
                <Icon name="down" />
              </button>
            </p>
          </div>
        </section>
        <section className="chapter" id="chapter-1">
          <div className="notice-card">
            <h2>Alan pays for coffee</h2>
            <p>
              One tap on “Pay ₹500”, and it looks done. In India, payments like this go through a system called UPI,
              billions of times a month. Here, each payment is a plane.
            </p>
            <p>Behind that tap, several computers must agree on what happened to the money.</p>
          </div>
        </section>
        <section className="chapter wide">
          <div className="notice-card">
            <h2>Every payment gets one boarding pass</h2>
            {pass}
            <Idea word="Why it matters">
              The pass can be scanned once. If the phone loses signal and sends the payment again, the bank sees the
              same pass and does not pay twice.
            </Idea>
          </div>
        </section>
        <section className="chapter">
          <div className="notice-card">
            <h2>The bank writes it down twice</h2>
            <p>
              ₹500 out of Alan’s account. ₹500 into the shop’s account. Both lines are written at the same moment, or
              neither is.
            </p>
            <Idea word="Double entry">
              Money is never made or lost, only moved. Add up both sides and they must match. Accountants have worked
              this way for over 500 years.
            </Idea>
          </div>
        </section>
        <section className="chapter">
          <div className="notice-card">
            <h2>Then the power goes out</h2>
            <p>
              The bank dies in the middle of a payment. Half-written lines are thrown away, so the books are never half
              right.
            </p>
            <p>When it wakes up, the phone shows the same pass again. ₹500 moves once. The extra copies are refused.</p>
          </div>
        </section>
        <section className="chapter">
          <div className="notice-card">
            <h2>The other bank goes silent</h2>
            <p>
              Did the money arrive? Nobody knows yet. Guessing would be dangerous: pay back too early and the money
              exists twice.
            </p>
            <Idea word="Holding">
              The money waits in a separate account while the bank keeps asking. Then it lands, or it comes back in
              full.
            </Idea>
          </div>
        </section>
        <section className="chapter">
          <div className="notice-card">
            <h2>A thief borrows an account</h2>
            <p>Eleven tricked people pay one account. The thief wants to move it all on before anyone notices.</p>
            <Idea word="Money mule">
              That borrowed account is called a mule. A model watches how money moves, spots the pattern and closes the
              gate for money going out.
            </Idea>
          </div>
        </section>
        <section className="chapter">
          <div className="notice-card">
            <h2>Count everything</h2>
            <p>
              After each crash, a separate program compares the bank’s books with every other record of the same
              payments.
            </p>
            <p className="result-line">
              <b>12 of 12</b> planned disasters survived
            </p>
            <p className="result-line">
              <b>22 of 22</b> checks passed after each one
            </p>
            <p className="result-line">
              <b>₹0</b> missing
            </p>
          </div>
        </section>
        <section className="chapter hero last">
          <div>
            <h2>Your turn. Make it lose a rupee.</h2>
            <p>
              Pick a disaster and watch what the bank does. You cannot break anything real: all people and money here
              are simulated.
            </p>
            <p className="buttons">
              <a className="go" href="#break">
                <Icon name="bolt" />
                Pick a disaster
              </a>
              <a className="ghost" href="#watch">
                Just watch the airport
              </a>
            </p>
          </div>
        </section>
      </div>
    </div>
  );
}
