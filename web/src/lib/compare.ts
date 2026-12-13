/** Compare chart maths (TASK 6) - pure functions, unit-tested in compare.test.ts.
 *
 *  align       series -> one shared timestamp grid; a missing bar is forward-filled from the previous
 *              one for at most `maxFill` bars (default 1) and flagged `filled`; longer gaps stay empty
 *  normalise   absolute | pct (% change from the first visible value) | rebased (first value = 100)
 *  difference  A - B in points, or (A - B) / B in %
 *  ratio       A / B
 */
export interface Bar { t: number; o: number; h: number; l: number; c: number; v?: number }

export type Norm = "abs" | "pct" | "rebased";
export type Overlay = "none" | "diff" | "ratio";
export type DiffUnit = "pts" | "pct";

export interface AlignedSeries { id: string; bars: (Bar | null)[]; filled: boolean[] }
export interface Aligned { t: number[]; series: AlignedSeries[] }

export const IST_MS = 19_800_000;

export function align(input: { id: string; bars: Bar[] }[], maxFill = 1): Aligned {
  const ts = new Set<number>();
  for (const s of input) for (const b of s.bars) ts.add(b.t);
  const t = [...ts].sort((a, b) => a - b);
  const series = input.map((s) => {
    const at = new Map(s.bars.map((b) => [b.t, b]));
    const bars: (Bar | null)[] = new Array(t.length).fill(null);
    const filled: boolean[] = new Array(t.length).fill(false);
    let last: Bar | null = null;
    let run = 0;
    for (let i = 0; i < t.length; i++) {
      const b = at.get(t[i]);
      if (b) { bars[i] = b; last = b; run = 0; continue; }
      if (last && run < maxFill) {
        // a filled bar repeats the last close (flat): it never invents a range
        bars[i] = { t: t[i], o: last.c, h: last.c, l: last.c, c: last.c, v: 0 };
        filled[i] = true;
        run++;
      } else {
        run++;
      }
    }
    return { id: s.id, bars, filled };
  });
  return { t, series };
}

/** First non-null close at or after index `from` - the base for % / rebased modes. */
export function baseValue(bars: (Bar | null)[], from = 0): number | null {
  for (let i = from; i < bars.length; i++) if (bars[i]) return bars[i]!.c;
  return null;
}

export function normValue(v: number, base: number | null, mode: Norm): number | null {
  if (mode === "abs") return v;
  if (base === null || base === 0) return null;
  return mode === "pct" ? ((v - base) / base) * 100 : (v / base) * 100;   // (v - base) / base: no 1.0000x rounding
}

export function normBar(b: Bar, base: number | null, mode: Norm): Bar | null {
  const f = (x: number) => normValue(x, base, mode);
  const o = f(b.o), h = f(b.h), l = f(b.l), c = f(b.c);
  return o === null || h === null || l === null || c === null ? null : { ...b, o, h, l, c };
}

export function normalise(bars: (Bar | null)[], mode: Norm, from = 0): (number | null)[] {
  const base = baseValue(bars, from);
  return bars.map((b) => (b ? normValue(b.c, base, mode) : null));
}

export function difference(a: (Bar | null)[], b: (Bar | null)[], unit: DiffUnit): (number | null)[] {
  return a.map((x, i) => {
    const y = b[i];
    if (!x || !y) return null;
    if (unit === "pts") return x.c - y.c;
    return y.c ? ((x.c - y.c) / y.c) * 100 : null;
  });
}

export function ratio(a: (Bar | null)[], b: (Bar | null)[]): (number | null)[] {
  return a.map((x, i) => {
    const y = b[i];
    return x && y && y.c ? x.c / y.c : null;
  });
}

/** Keep only the grid points whose IST time of day is inside [from, to] ("HH:MM"). */
export function inWindow(t: number, from: string, to: string): boolean {
  const m = Math.floor(((t + IST_MS) % 86_400_000) / 60_000);
  const [fh, fm] = from.split(":").map(Number), [th, tm] = to.split(":").map(Number);
  return m >= fh * 60 + fm && m <= th * 60 + tm;
}

export function windowFilter(a: Aligned, from: string, to: string): Aligned {
  const keep = a.t.map((t) => inWindow(t, from, to));
  return { t: a.t.filter((_, i) => keep[i]),
    series: a.series.map((s) => ({ ...s, bars: s.bars.filter((_, i) => keep[i]), filled: s.filled.filter((_, i) => keep[i]) })) };
}

/** Merge a live candle into a series (same bucket replaces, a newer one appends). */
export function mergeLive(bars: Bar[], c: Bar): Bar[] {
  if (!bars.length) return [c];
  const last = bars[bars.length - 1];
  if (c.t === last.t) return [...bars.slice(0, -1), c];
  if (c.t > last.t) return [...bars, c];
  return bars;
}

/** Prepend / append fetched bars without duplicates (lazy loading on scroll). */
export function mergeBars(bars: Bar[], more: Bar[]): Bar[] {
  const m = new Map(bars.map((b) => [b.t, b]));
  for (const b of more) if (!m.has(b.t)) m.set(b.t, b);
  return [...m.values()].sort((x, y) => x.t - y.t);
}

// ---------------------------------------------------------------- time ranges
export type RangePreset = "today" | "2d" | "5d" | "1w" | "1m" | "3m" | "custom";
export const RANGE_TF: Record<Exclude<RangePreset, "custom">, string> = { today: "1m", "2d": "3m", "5d": "5m", "1w": "15m", "1m": "1h", "3m": "1d" };
const DAY = 86_400_000;

/** IST midnight of the day containing t. */
export function istMidnight(t: number): number {
  return Math.floor((t + IST_MS) / DAY) * DAY - IST_MS;
}

/** [from, to] for a preset ending at `now`. 2D / 5D count weekdays (trading days), 1W / 1M / 3M calendar time. */
export function presetRange(p: Exclude<RangePreset, "custom">, now: number): { from: number; to: number } {
  if (p === "today") return { from: istMidnight(now), to: now };
  if (p === "2d" || p === "5d") {
    let need = p === "2d" ? 2 : 5;
    let d = istMidnight(now);
    for (;;) {
      const wd = new Date(d + IST_MS).getUTCDay();
      if (wd !== 0 && wd !== 6) need--;
      if (need === 0) break;
      d -= DAY;
    }
    return { from: d, to: now };
  }
  const days = p === "1w" ? 7 : p === "1m" ? 30 : 92;
  return { from: now - days * DAY, to: now };
}

export const TF_MS: Record<string, number> = { "1m": 60e3, "2m": 120e3, "3m": 180e3, "5m": 300e3, "15m": 900e3, "30m": 1800e3, "1h": 3600e3, "1d": 86_400e3, "1w": 604_800e3 };

/** Price axis per series in Absolute mode: series of similar size (within 1.5x of the first, e.g. a future
 *  and its index) share the right axis so the gap between them is visible; the first very different one
 *  (e.g. RELIANCE next to NIFTY) gets the left axis; any others get their own hidden scale. */
export function scaleIds(levels: (number | null)[]): string[] {
  const ref = levels[0];
  let left = false;
  return levels.map((v, i) => {
    if (i === 0) return "right";
    if (ref && v && v / ref < 1.5 && ref / v < 1.5) return "right";
    if (!left) { left = true; return "left"; }
    return `s${i}`;
  });
}
