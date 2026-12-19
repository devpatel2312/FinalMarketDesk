/** Support / resistance and their type (WTT / WTB / Strong), per the desk's definition.
 *
 *  Resistance (call side): among CALL strikes from the first strike BELOW the price up to the OTM end,
 *    the highest OI (and separately the highest Volume). Ties -> the strike closest to the price.
 *  Support (put side): among PUT strikes from the first strike ABOVE the price down to the OTM end,
 *    the highest OI (and separately Volume). Ties -> closest to the price.
 *  The level itself is the 100% (blue) cell.
 *  Type: look at the 2nd-highest value in the same range. If it is >= threshold% (75) of the level:
 *    - its strike is above the level  -> WTT (weak towards top) on that strike
 *    - its strike is below the level  -> WTB (weak towards bottom) on that strike
 *    That 2nd-highest cell is shown in the darkest yellow. Otherwise the level is Strong.
 *
 *  This is per column. Once the server's level is known, withTags() replaces the tags by those of the level card.
 */
import type { SRCurrent } from "./sr";
import { withEvent } from "./srLevel";
import type { Row } from "./types";

export type Side = "ce" | "pe";
export type Field = "oi" | "volume";
export type LevelType = "strong" | "wtt" | "wtb";

export interface Level {
  side: Side;
  field: Field;
  strike: number;            // the support / resistance strike (blue)
  value: number;
  max: number;               // = value; base for "% of max" in this column
  type: LevelType;
  weakStrike: number | null; // WTT / WTB strike (darkest yellow)
  weakPct: number | null;
  tags?: Map<number, string>; // RES / SUP / WTT / WTB as on the level card; missing = use the column's own
  range: Set<number>;        // strikes considered (calls: one below the price and up, puts: one above and down)
}

/** Calls: from the first strike below the price upward. Puts: from the first strike above the price downward. */
export function levelRange(strikes: number[], price: number, side: Side): number[] {
  const ks = [...strikes].sort((a, b) => a - b);
  const above = ks.findIndex((k) => k > price), atOrAbove = ks.findIndex((k) => k >= price);
  return side === "ce" ? ks.slice(Math.max(0, (atOrAbove < 0 ? ks.length : atOrAbove) - 1)) : ks.slice(0, above < 0 ? ks.length : above + 1);
}

export function findLevel(rows: Row[], side: Side, field: Field, price: number | null, threshold = 75): Level | null {
  if (price === null || !rows.length) return null;
  const val = new Map<number, number>();
  for (const r of rows) {
    const v = r[side]?.[field];
    if (typeof v === "number" && Number.isFinite(v)) val.set(r.strike, v);
  }
  const range = levelRange([...val.keys()], price, side);
  let best: number | null = null;
  for (const k of range) {
    const v = val.get(k)!;
    if (v <= 0) continue;
    const b = best === null ? -1 : val.get(best)!;
    if (v > b || (v === b && Math.abs(k - price) < Math.abs(best! - price))) best = k;
  }
  if (best === null) return null;
  const max = val.get(best)!;
  let second: number | null = null;
  for (const k of range) {
    if (k === best) continue;
    const v = val.get(k)!;
    const s = second === null ? -1 : val.get(second)!;
    if (v > s || (v === s && Math.abs(k - price) < Math.abs(second! - price))) second = k;
  }
  const secondPct = second === null ? null : (val.get(second)! / max) * 100;
  const weak = second !== null && secondPct! >= threshold;
  return {
    side, field, strike: best, value: max, max, range: new Set(range),
    type: !weak ? "strong" : second! > best ? "wtt" : "wtb",
    weakStrike: weak ? second : null, weakPct: weak ? secondPct : null,
  };
}

export interface Levels { resistance: Record<Field, Level | null>; support: Record<Field, Level | null> }

export function findLevels(rows: Row[], price: number | null, threshold = 75): Levels {
  return {
    resistance: { oi: findLevel(rows, "ce", "oi", price, threshold), volume: findLevel(rows, "ce", "volume", price, threshold) },
    support: { oi: findLevel(rows, "pe", "oi", price, threshold), volume: findLevel(rows, "pe", "volume", price, threshold) },
  };
}

/** Tags as on the level cards: the level in the column(s) it was picked by, and its WTT / WTB strike in the column that decided it. */
export function withTags(l: Levels, sr: Pick<SRCurrent, "support" | "resistance"> | null | undefined, rise: number): Levels {
  const one = (cols: Record<Field, Level | null>, side: SRCurrent["support"], name: string) => {
    if (!side) return cols;
    const { now } = withEvent(side, rise);
    if (!now) return cols;
    const put = (f: Field): Level | null => {
      const c = cols[f], tags = new Map<number, string>();
      if (side.leader_metric === f || side.leader_metric === "oi+vol") tags.set(side.strike, name);
      if ((now.state === "WTT" || now.state === "WTB") && now.challenger !== null && (now.metric === f || now.metric === "either")) tags.set(now.challenger, now.state);
      return c && { ...c, tags };
    };
    return { oi: put("oi"), volume: put("volume") };
  };
  return { resistance: one(l.resistance, sr?.resistance ?? null, "RES"), support: one(l.support, sr?.support ?? null, "SUP") };
}

export function levelLabel(l: Level | null, fmt: (n: number) => string): string {
  if (!l) return "—";
  if (l.type === "strong") return "Strong";
  return `${l.type === "wtt" ? "WTT" : "WTB"} ${fmt(l.weakStrike!)}`;
}
