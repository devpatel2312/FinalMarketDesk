// Pure order-flow analytics derived from footprint candles and the ladder (no drawing, unit-tested):
//  * volumeProfile: bull/bear volume per price bucket over a candle range, with POC and the 70 % value area
//  * developingPoc: POC of the session so far, per candle (resets each session day)
//  * cumulativeDelta: running sum of candle delta, per candle (resets each session day)
//  * srZones: strongest resting support / resistance buckets from the ladder, adjacent buckets merged
import type { ChartCandle, LadderRow } from "./types";

/** bullVal / bearVal: traded premium value in Rs; valKnown = false when some cells have no recorded value. */
export interface VpRow { price: number; bull: number; bear: number; total: number; bullVal: number; bearVal: number; valKnown: boolean }
export type VpMode = "total" | "delta";
export interface VolumeProfile { rows: VpRow[]; max: number; total: number; poc: number | null; vah: number | null; val: number | null }

export const VALUE_AREA = 0.7;

/** Session key of a candle: calendar day in the chart's time zone (offset in ms). */
export const sessionKey = (t: number, tzOffsetMs: number) => Math.floor((t + tzOffsetMs) / 86_400_000);

/** Volume profile of candles [from, to] (inclusive indices). Value area: grow from the POC towards the larger neighbour. */
export function volumeProfile(candles: ChartCandle[], from: number, to: number): VolumeProfile {
  const acc = new Map<number, VpRow>();
  for (let i = Math.max(0, from); i <= Math.min(candles.length - 1, to); i++) {
    const cells = candles[i]?.cells;
    if (!cells || candles[i].status === "no_orderflow") continue;
    for (const k in cells) {
      const p = parseFloat(k), c = cells[k];
      const r = acc.get(p) ?? { price: p, bull: 0, bear: 0, total: 0, bullVal: 0, bearVal: 0, valKnown: true };
      r.bull += c.bull; r.bear += c.bear; r.total += c.bull + c.bear;
      if (c.val) { r.bullVal += c.val.bull; r.bearVal += c.val.bear; } else if (c.bull + c.bear > 0) r.valKnown = false;
      acc.set(p, r);
    }
  }
  const rows = [...acc.values()].filter((r) => r.total > 0).sort((a, b) => a.price - b.price);
  if (!rows.length) return { rows, max: 0, total: 0, poc: null, vah: null, val: null };
  let pi = 0, total = 0;
  rows.forEach((r, i) => { total += r.total; if (r.total > rows[pi].total) pi = i; });
  let lo = pi, hi = pi, inVa = rows[pi].total;
  while (inVa < total * VALUE_AREA && (lo > 0 || hi < rows.length - 1)) {
    const up = hi < rows.length - 1 ? rows[hi + 1].total : -1;
    const dn = lo > 0 ? rows[lo - 1].total : -1;
    if (up >= dn) inVa += rows[++hi].total; else inVa += rows[--lo].total;
  }
  return { rows, max: rows[pi].total, total, poc: rows[pi].price, vah: rows[hi].price, val: rows[lo].price };
}

/** Bar size of a profile row: everything traded, or the size of buy minus sell. */
export const vpSize = (r: VpRow, mode: VpMode) => (mode === "delta" ? Math.abs(r.bull - r.bear) : r.total);

/** Developing POC per candle index (null before the session's first footprint). */
export function developingPoc(candles: ChartCandle[], tzOffsetMs: number): (number | null)[] {
  const out: (number | null)[] = [];
  let day = NaN, acc = new Map<number, number>(), poc: number | null = null, best = 0;
  for (const c of candles) {
    const d = sessionKey(c.t, tzOffsetMs);
    if (d !== day) { day = d; acc = new Map(); poc = null; best = 0; }
    if (c.cells && c.status !== "no_orderflow") {
      for (const k in c.cells) {
        const p = parseFloat(k), v = (acc.get(p) ?? 0) + c.cells[k].bull + c.cells[k].bear;
        acc.set(p, v);
        if (v > best || (v === best && poc !== null && p < poc)) { best = v; poc = p; }
      }
    }
    out.push(poc);
  }
  return out;
}

/** Cumulative delta per candle index (session reset); candles without order flow carry the running value. */
export function cumulativeDelta(candles: ChartCandle[], tzOffsetMs: number): number[] {
  const out: number[] = [];
  let day = NaN, sum = 0;
  for (const c of candles) {
    const d = sessionKey(c.t, tzOffsetMs);
    if (d !== day) { day = d; sum = 0; }
    if (c.status !== "no_orderflow") sum += c.delta ?? 0;
    out.push(sum);
  }
  return out;
}

export interface SrZone { kind: "support" | "resistance"; lo: number; hi: number; dq: number; rank: number }

/** Top-n support and top-n resistance zones (bucket lower edges; hi = upper edge). Adjacent strong buckets merge. */
export function srZones(ladder: Iterable<LadderRow>, bucket: number, n = 3, minShare = 0.35): SrZone[] {
  const rows = [...ladder];
  const out: SrZone[] = [];
  for (const kind of ["resistance", "support"] as const) {
    const col = kind === "resistance" ? 1 : 2;
    const vals = rows.filter((r) => r[col] > 0).sort((a, b) => b[col] - a[col]);
    if (!vals.length) continue;
    const floor = vals[0][col] * minShare;
    const zones: SrZone[] = [];
    for (const r of vals) {
      if (r[col] < floor || zones.length >= n) break;
      const z = zones.find((x) => r[0] >= x.lo - bucket - 1e-9 && r[0] <= x.hi + 1e-9);
      if (z) { z.lo = Math.min(z.lo, r[0]); z.hi = Math.max(z.hi, r[0] + bucket); z.dq += r[col]; continue; }
      zones.push({ kind, lo: r[0], hi: r[0] + bucket, dq: r[col], rank: zones.length + 1 });
    }
    out.push(...zones);
  }
  return out;
}
