// Support / resistance lines of the order-flow chart: the option chain's own levels (S/R engine), plus the
// second-highest strike of each side, which is the WTT / WTB strike once it reaches the threshold.
import type { SRCurrent } from "../lib/sr";
import { levelPct } from "../lib/srLevel";

export interface SrLine {
  price: number; tone: "resistance" | "support" | "weak" | "second"; label: string;
}

export function srLines(d: SRCurrent | null | undefined): SrLine[] {
  if (!d) return [];
  const out: SrLine[] = [];
  const fmt = (k: number) => k.toLocaleString("en-IN");
  for (const [side, name, letter, tone] of [[d.resistance, "Resistance", "R", "resistance"], [d.support, "Support", "S", "support"]] as const) {
    if (!side) continue;
    out.push({ price: side.strike, tone, label: `${name} ${fmt(side.strike)} · ${side.label} 100%` });
    const b = levelPct(side);                             // same choice and % as the option chain's level card
    if (b.strike === null || b.pct <= 0) continue;
    const weak = b.kind === "above" ? "WTT" : b.kind === "below" ? "WTB" : null;
    out.push({ price: b.strike, tone: weak ? "weak" : "second",
      label: `${letter} ${weak ?? "2nd"} ${fmt(b.strike)} · ${b.pct.toFixed(1)}%` });
  }
  return out;
}
