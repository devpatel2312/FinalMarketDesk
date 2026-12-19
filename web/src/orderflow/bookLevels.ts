// The largest resting resistance above the market and support below it, from the liquidity ladder (option books, each level
// moved to its index price with Black-76). Follows the market; far away quotes and small back-and-forth changes are ignored.
import type { SrLine } from "./srLines";
import { compact } from "./state";
import type { LadderRow } from "./types";

export const RANGE = 0.01;             // only levels within 1% of the price
export const LEAD = 1.2;               // another level takes over when it is 20% larger ...
export const HOLD_MS = 3_000;          // ... for this long

interface Held { price: number; since: number | null }

export class BookLevels {
  private held: { resistance: Held | null; support: Held | null } = { resistance: null, support: null };
  lines: SrLine[] = [];

  reset(): void { this.held = { resistance: null, support: null }; this.lines = []; }

  update(ladder: Map<number, LadderRow>, spot: number | null | undefined, bucket: number | null, now: number): void {
    this.lines = [];
    if (!spot || !bucket) return;
    for (const side of ["resistance", "support"] as const) {
      const col = side === "resistance" ? 1 : 2, sign = side === "resistance" ? 1 : -1;
      const size = (r: LadderRow | undefined) => {
        const away = r ? (r[0] + bucket / 2 - spot) * sign : -1;
        return r && away >= 0 && away <= spot * RANGE ? r[col] : 0;
      };
      let best: LadderRow | null = null;
      for (const r of ladder.values()) if (size(r) > (best ? best[col] : 0)) best = r;
      if (!best) { this.held[side] = null; continue; }
      let h = this.held[side];
      const kept = h ? size(ladder.get(h.price)) : 0;                  // 0: traded away, pulled, or the price went through it
      if (!h || !kept) h = { price: best[0], since: null };
      else if (best[0] === h.price || best[col] < kept * LEAD) h.since = null;
      else if (h.since === null) h.since = now;
      else if (now - h.since >= HOLD_MS) h = { price: best[0], since: null };
      this.held[side] = h;
      const fmt = (v: number) => v.toLocaleString("en-IN", { maximumFractionDigits: 2 });
      this.lines.push({ price: h.price + bucket / 2, tone: side === "resistance" ? "bookResistance" : "bookSupport",
        name: side === "resistance" ? "Book resistance" : "Book support", value: fmt(h.price), note: compact(size(ladder.get(h.price))) });
    }
  }
}
