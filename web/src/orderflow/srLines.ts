// Support / resistance lines of the order-flow chart: the same levels and WTT / WTB strikes as the
// option chain's level cards, plus the closest other strike ("2nd") while a level is strong or has just shifted.
import type { SRCurrent } from "../lib/sr";
import { levelPct, withEvent } from "../lib/srLevel";

export interface SrLine {
  price: number; tone: "resistance" | "support" | "weak" | "second" | "top" | "bottom" | "bookResistance" | "bookSupport";
  /** the label: what it is, its price and a short extra (% of the level, size in the book) */
  name: string; value: string; note?: string;
}

/** The kinds of lines that can be put on or taken off the chart. */
export const LINE_GROUPS = [
  { id: "levels", name: "Support / Resistance", tones: ["support", "resistance"] },
  { id: "expected", name: "Expected top / bottom", tones: ["top", "bottom"] },
  { id: "weak", name: "WTT / WTB", tones: ["weak"] },
  { id: "second", name: "2nd highest", tones: ["second"] },
  { id: "book", name: "Book support / resistance", tones: ["bookSupport", "bookResistance"] },
  { id: "expiry", name: "Last expiry \u00b1 18 lines", tones: [] },
  { id: "delta", name: "Custom delta 50% boxes", tones: [] },
] as const satisfies readonly { id: string; name: string; tones: readonly SrLine["tone"][] }[];
export type LineGroup = (typeof LINE_GROUPS)[number]["id"];
export type ShownLines = Record<LineGroup, boolean>;
export const DEFAULT_LINES: ShownLines = { levels: true, expected: true, weak: true, second: true, book: true, expiry: false, delta: false };

/** Custom-delta boxes (app/delta_boxes.py): one box from the PE strike nearest 50 % custom delta (usually its bottom) to the CE strike
 *  nearest 50 % (usually its top); a single line when they are the same strike. On the chart's day: the box now (live) and the
 *  last close's box (static); every earlier day its own closing box over that day only. */
export interface DeltaBox { day: "now" | "close" | "past"; lo: number; hi: number; ce: number | null; pe: number | null; label: string;
  /** ms: where it starts, and where it ends (null: up to now) */
  from: number; to: number | null }
type Box = { lo: number; hi: number; ce: number | null; pe: number | null };
export interface DeltaBoxes { state: string; error?: string | null; today?: Box | null; yesterday?: ({ date: string } & Box) | null }
export interface DeltaBoxDays { days: ({ date: string } & Box)[] }
export const DELTA_DAYS = [5, 10, 20, 60, 125];
const at = (d: string, hm: string) => Date.parse(`${d}T${hm}:00+05:30`);
const dm = (d: string) => new Date(`${d}T00:00:00Z`).toLocaleDateString("en-IN", { day: "2-digit", month: "short", timeZone: "UTC" });
export function deltaBoxes(now: DeltaBoxes | null | undefined, days: DeltaBoxDays | null | undefined, today: string): DeltaBox[] {
  const out: DeltaBox[] = [];
  const box = (b: Box, day: DeltaBox["day"], from: number, to: number | null, label: string) =>
    out.push({ day, lo: b.lo, hi: b.hi, ce: b.ce, pe: b.pe, from, to, label });
  for (const d of days?.days ?? []) if (d.date < today) box(d, "past", at(d.date, "09:15"), at(d.date, "15:30"), `\u0394 box ${dm(d.date)} close`);
  const last = now?.yesterday ?? [...(days?.days ?? [])].reverse().find((d) => d.date < today);
  if (last) box(last, "close", at(today, "09:15"), null, `\u0394 box last close (${dm(last.date)})`);
  if (now?.state === "done" && now.today) box(now.today, "now", at(today, "09:15"), null, "\u0394 box now");
  return out;
}

export const shownOnly = (lines: SrLine[], on: ShownLines): SrLine[] =>
  lines.filter((l) => LINE_GROUPS.some((g) => on[g.id] && (g.tones as readonly string[]).includes(l.tone)));

/** From line to line, starting from the closing price of the last expiry. */
const EXPIRY_GAPS = [30, 60, 90, 120, 180, 270, 300, 360, 450];
/** Points above and below that price: 30, 90, 180, 300, 480, 750, 1050, 1410, 1860. */
export const EXPIRY_STEPS = EXPIRY_GAPS.map((_, i) => EXPIRY_GAPS.slice(0, i + 1).reduce((a, b) => a + b, 0));
export interface ExpiryLine { price: number; label: string }
export function expiryLines(close: number | null | undefined): ExpiryLine[] {
  if (!close) return [];
  return [...[...EXPIRY_STEPS].reverse(), ...EXPIRY_STEPS.map((s) => -s)]
    .map((s) => ({ s, price: Math.round((close + s) * 100) / 100 })).filter((x) => x.price > 0)
    .map(({ s, price }) => ({ price, label: `${s > 0 ? "+" : "\u2212"}${Math.abs(s)}  ${price.toLocaleString("en-IN", { maximumFractionDigits: 2 })}` }));
}

export const WEAKNESS_BASE = 40;                 // % taken off the weakness first (Settings > Expected top / bottom)
const PER_POINT = 0.016;                        // multiplier per point between the level and the WTT / WTB strike

/** Expected top (from resistance) or bottom (from support): the level moved towards its WTT / WTB strike.
 *  Support 25,000 WTB 24,900 at 75%: (75 - 40) x (100 x 0.016) = 56 points down = 24,944. */
export function expectedPrice(level: number, challenger: number, pct: number, base = WEAKNESS_BASE): number {
  const gap = challenger - level;                                       // + = WTT (up), - = WTB (down)
  return Math.round((level + Math.max(0, pct - base) * gap * PER_POINT) * 100) / 100;
}

export function srLines(d: SRCurrent | null | undefined, base = WEAKNESS_BASE, rise = 5): SrLine[] {
  if (!d) return [];
  const out: SrLine[] = [];
  const fmt = (k: number) => k.toLocaleString("en-IN", { maximumFractionDigits: 2 });
  for (const [side, name, letter, tone] of [[d.resistance, "Resistance", "R", "resistance"], [d.support, "Support", "S", "support"]] as const) {
    if (!side) continue;
    const current = withEvent(side, rise);
    const b = levelPct(current.level);                                           // same choice and % as the option chain's level card
    const code = side.state?.code ?? "";
    const currentState = current.now?.state;
    const type = currentState === "SHIFT" ? "-" : currentState === "STRONG" ? "Strong" : currentState ?? (code.endsWith("_WTT") || side.lean === "WTT" ? "WTT"
      : code.endsWith("_WTB") || side.lean === "WTB" ? "WTB" : code.includes("SHIFT_") ? "-" : "Strong");
    const origin = current.now?.origin ?? (code.includes("SHIFT_UP") ? "BOTTOM" : code.includes("SHIFT_DOWN") ? "TOP" : null);
    const shift = origin ? `Shifted from ${origin === "TOP" ? "Top" : "Bottom"}` : undefined;
    const moved = b.strike !== null && (b.kind === "above" || b.kind === "below");        // a strong level is used as it is
    const price = moved ? expectedPrice(side.strike, b.strike!, b.pct, base) : side.strike;
    out.push({ price: side.strike, tone, name: `${name} ${type}`, value: fmt(side.strike), ...(shift ? { note: shift } : {}) });
    // on the level itself it would only repeat the level's line
    if (price !== side.strike) out.push({ price, tone: tone === "resistance" ? "top" : "bottom", name: tone === "resistance" ? "Expected top" : "Expected bottom", value: fmt(Math.round(price * 10) / 10) });
    if (b.strike === null || b.pct <= 0) continue;
    const weak = b.kind === "above" ? "WTT" : b.kind === "below" ? "WTB" : null;
    out.push({ price: b.strike, tone: weak ? "weak" : "second",
      name: `${letter} ${weak ?? "2nd"}`, value: fmt(b.strike), note: `${b.pct.toFixed(0)}%` });
  }
  return out;
}
