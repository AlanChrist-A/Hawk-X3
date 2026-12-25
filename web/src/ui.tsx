// ui.tsx - small shared pieces: icons, words for each state, flipping letters, sliders.
import { useEffect, useState, type ReactNode } from "react";
import type { Frame, Payment } from "./feed";

// ---- Icons: one set, one line weight, drawn here so nothing is downloaded.
// Each value is an SVG path: M = move the pen, L = line, C = curve, h/v = sideways/up-down.
const ICONS = {
  plane:
    "M21 12c0-1-1-1.500-2.500-1.500H14L9.500 4H7.500l2 6.500H5.500L4 8.500H2.500L3.500 12l-1 3.500H4l1.500-2h4l-2 6.500h2l4.500-6.500h4.500C20 13.500 21 13 21 12Z",
  board: "M3 5h18v12H3zM3 9h18M3 13h18M9 17v3M15 17v3",
  bolt: "M13 2 5 13.500h6L10 22l8.500-12H12.500z",
  route:
    "M6 19a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5ZM18 10a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5ZM8.500 16.500H15a3 3 0 0 0 0-6H9a3 3 0 0 1 0-6h4",
  shield: "M12 3 5 5.500V11c0 5 3 8 7 10 4-2 7-5 7-10V5.500zM9 11.500l2.200 2.200L15.200 9.500",
  check: "M4.500 12.500 10 18 19.500 7",
  hold: "M4 12a8 5 0 1 0 16 0 8 5 0 1 0-16 0M12 4.500 14.500 7 12 9.500",
  stop: "M8 3h8l5 5v8l-5 5H8l-5-5V8zM8 12h8",
  back: "M9 6 4 11l5 5M4 11h10a5 5 0 0 1 0 10h-2",
  play: "M7 4.500v15l12-7.500z",
  pause: "M8 5v14M16 5v14",
  next: "M9 5l7 7-7 7",
  prev: "M15 5l-7 7 7 7",
  tower: "M8 21h8M10 21l-1-9h6l-1 9M7 6h10l-1.500 6h-7zM12 6V3",
  ticket: "M3 7h18v3.500a1.800 1.800 0 0 0 0 3.500v3H3v-3a1.800 1.800 0 0 0 0-3.500zM14.500 7v10",
  file: "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6",
  signal: "M4 18a12 12 0 0 1 16 0M7 14.500a8 8 0 0 1 4-2M12 21h.01M4 4l16 16",
  down: "M12 4v15M6 13l6 6 6-6",
  help: "M9 9a3 3 0 1 1 4 2.800c-.7.300-1 .8-1 1.700M12 17h.01M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z",
  person: "M12 11a3.500 3.500 0 1 0 0-7 3.500 3.500 0 0 0 0 7ZM5 20c.5-4 3-6 7-6s6.500 2 7 6",
  scale: "M12 4v16M7 20h10M5 7h14M5 7l-3 7h6zM19 7l-3 7h6z",
  close: "M6 6l12 12M18 6 6 18",
} as const;
// The allowed icon names, taken from the list above. A typing mistake becomes a compile error.
export type IconName = keyof typeof ICONS;
// One icon. currentColor means: the same colour as the text around it. aria-hidden: a screen reader skips the decoration.
export const Icon = ({ name, size = 22 }: { name: IconName; size?: number }) => (
  <svg
    className="icon"
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth={2}
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
  >
    <path d={ICONS[name]} />
  </svg>
);

// ---- Words and numbers.
// Paise to rupees without decimals. "en-IN" writes 1,00,000 the Indian way.
export const rupees = (paise: number) => "₹" + Math.round(paise / 100).toLocaleString("en-IN");
// With paise, for the books and the pass.
export const exact = (paise: number) =>
  "₹" + (paise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
// Seconds since 1970 to Indian clock time.
export const clock = (s: number) =>
  new Date(s * 1000).toLocaleTimeString("en-IN", { hour12: false, timeZone: "Asia/Kolkata" });
// A waiting time in the largest sensible unit.
export const age = (s: number) =>
  s < 60
    ? `${Math.round(s)} s`
    : s < 3600
      ? `${Math.round(s / 60)} min`
      : s < 172800
        ? `${Math.round(s / 3600)} h`
        : `${Math.round(s / 86400)} days`;
// "UNKNOWN_SETTLEMENT" -> "Unknown settlement".
export const words = (s: string) => s.charAt(0) + s.slice(1).toLowerCase().replaceAll("_", " ");
// A short flight number. The real bank has long ids, the browser model short ones (p12).
export const flight = (id: string) =>
  "HX " + (id.length > 20 ? id.slice(0, 4).toUpperCase() : id.slice(1).padStart(3, "0"));
// The name behind an account id.
export const who = (f: Frame, id: string | null) =>
  id === "outside" || !id ? "Other bank" : (f.names[id] ?? "Customer");

/** The same name inside a sentence: "to another bank", not "to Other bank". */
export const whom = (f: Frame, id: string | null) => who(f, id).replace("Other bank", "another bank");

/** A short airport-style code: Customer 18 = C18, Shop 2 = S02, Mule 1 = M01, another bank = EXT. */
export const code = (name: string) =>
  name === "Other bank"
    ? "EXT"
    : /\d/.test(name)
      ? name[0]!.toUpperCase() + name.replace(/\D/g, "").padStart(2, "0")
      : name.replace(/ .*/, "").slice(0, 6).toUpperCase();

// The type of all payment states, reused from Payment.
type State = Payment["state"];
// For each state: the word on the board, its icon, its colour, and what it means.
export const STATUS: Record<State, { word: string; icon: IconName; tone: string; means: string }> = {
  POSTED: {
    word: "Arrived",
    icon: "check",
    tone: "ok",
    means: "The money is in the other account. Both sides are written in the books.",
  },
  PENDING: {
    word: "Holding",
    icon: "hold",
    tone: "wait",
    means: "The money left the sender and is parked safely until the other bank answers.",
  },
  REVERSED: {
    word: "Returned",
    icon: "back",
    tone: "back",
    means: "The other bank never took it, so the sender got every paisa back.",
  },
  FAILED: { word: "Stopped", icon: "stop", tone: "stop", means: "The bank refused it before any money moved." },
  REFUNDED: { word: "Refunded", icon: "back", tone: "back", means: "The money was sent back later as a refund." },
};
// The bank's error codes, in words.
const WHY: Record<string, string> = {
  ACCOUNT_BLOCKED: "Security had stopped this account.",
  SENDER_NOT_ACTIVE: "Security had stopped this account.",
  INSUFFICIENT_FUNDS: "There was not enough money in the account.",
  OTHER_BANK_REFUSED: "The other bank refused it.",
  BENEFICIARY_BANK_DECLINED: "The other bank refused it.",
  NEVER_ARRIVED: "It never arrived at the other bank.",
  VOIDED: "It never arrived at the other bank.",
};
// Why a payment was refused, or null.
export const because = (p: Payment) => (p.why ? (WHY[p.why] ?? words(p.why)) : null);
// Icon plus word. Never colour alone, so colour-blind visitors can read it too.
export const Status = ({ state }: { state: State }) => (
  <span className={`status ${STATUS[state].tone}`}>
    <Icon name={STATUS[state].icon} size={20} />
    <Flap text={STATUS[state].word} />
  </span>
);

/**
 * A word that flips like on an airport board when it changes. key = the word: a new word is a new element, so it flips.
 * CAREFUL: do not flip each letter by itself. The board has about 300 letters, and that many moving parts at once made laptops stutter.
 */
export const Flap = ({ text }: { text: string }) => (
  <span className="flap">
    <span key={text}>{text}</span>
  </span>
);

/** Scrolls softly to something on the page, or jumps there when the visitor wants less motion. "nearest" does nothing when it is already on the screen. */
export const glide = (selector: string, block: ScrollLogicalPosition = "start") =>
  document.querySelector(selector)?.scrollIntoView({
    behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
    block,
  });

/** True when the visitor's computer asks for less motion. */
// useState with a function: matchMedia is asked only once.
export function useStill() {
  const [still, set] = useState(() => matchMedia("(prefers-reduced-motion: reduce)").matches);
  // Also listen, because the setting can change while the page is open.
  useEffect(() => {
    const m = matchMedia("(prefers-reduced-motion: reduce)"),
      on = () => set(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return still;
}

// A labelled slider with its value next to it.
export function Slider({
  label,
  value,
  min,
  max,
  step = 1,
  unit,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  unit: (v: number) => string;
  onChange: (v: number) => void;
}) {
  return (
    <label className="slider">
      <span>{label}</span>
      <output>{unit(value)}</output>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        aria-valuetext={unit(value)}
        onChange={(e) => onChange(+e.target.value)}
        // The + turns the slider's text into a number. --at tells the CSS how much of the bar to colour.
        style={{ "--at": `${((value - min) / (max - min)) * 100}%` } as React.CSSProperties}
      />
    </label>
  );
}

/** A number that rolls to its new value. */
// Shows a number that moves from the old value to the new one.
export function Rolling({ value, show }: { value: number; show: (v: number) => ReactNode }) {
  const [now, set] = useState(value);
  const still = useStill();
  // Runs when the target changes.
  useEffect(() => {
    // Less motion wanted: jump straight to the value.
    if (still) {
      set(value);
      return;
    }
    // raf = the ticket for the next picture; v = the number shown now.
    let raf = 0,
      last = performance.now(),
      v = now;
    const tick = (t: number) => {
      v += (value - v) * (1 - Math.exp(-(t - last) / 120)); // Starts from the number on screen, so a new value never makes it jump.
      last = t;
      // Close enough: show the exact value and stop.
      if (Math.abs(value - v) < 0.5) {
        set(value);
        return;
      }
      set(v);
      // Ask the browser for the next picture.
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    // Clean up when a newer value arrives in the middle.
    return () => cancelAnimationFrame(raf);
  }, [value, still]); // `now` is left out on purpose: it is only the starting point.
  return <>{show(now)}</>;
}
