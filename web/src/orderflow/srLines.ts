// Support / resistance lines of the order-flow chart: the same levels and WTT / WTB strikes as the
// option chain's level cards, plus the closest other strike ("2nd") while a level is strong or has just shifted.
import type { SRCurrent } from "../lib/sr";
import { levelPct, withEvent } from "../lib/srLevel";

export interface SrLine {
  price: number; tone: "resistance" | "support" | "weak" | "second" | "top" | "bottom"; label: string;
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
    const b = levelPct(withEvent(side, rise).level);                             // same choice and % as the option chain's level card
    out.push({ price: side.strike, tone, label: `${name} ${fmt(side.strike)} · ${side.label} 100%` });
    const moved = b.strike !== null && (b.kind === "above" || b.kind === "below");        // a strong level is used as it is
    const price = moved ? expectedPrice(side.strike, b.strike!, b.pct, base) : side.strike;
    out.push(tone === "resistance" ? { price, tone: "top", label: `EXPECTED TOP ${fmt(price)}` } : { price, tone: "bottom", label: `EXPECTED BOTTOM ${fmt(price)}` });
    if (b.strike === null || b.pct <= 0) continue;
    const weak = b.kind === "above" ? "WTT" : b.kind === "below" ? "WTB" : null;
    out.push({ price: b.strike, tone: weak ? "weak" : "second",
      label: `${letter} ${weak ?? "2nd"} ${fmt(b.strike)} · ${b.pct.toFixed(1)}%` });
  }
  return out;
}
