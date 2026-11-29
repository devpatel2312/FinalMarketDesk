export interface Candle { t: number; o: number; h: number; l: number; c: number; v?: number; oi?: number | null }

export const TF_SECONDS: Record<string, number> = {
  "1s": 1, "5s": 5, "15s": 15, "30s": 30, "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "1d": 86400,
};
export const IST_OFFSET_MS = 19_800_000;
export const MAX_CANDLES = 5000;

export function bucketStart(ts: number, tf: string, offsetMs = IST_OFFSET_MS): number {
  const step = TF_SECONDS[tf] * 1000;
  if (TF_SECONDS[tf] < 86400) return ts - (ts % step);
  return ts + offsetMs - ((ts + offsetMs) % step) - offsetMs;
}

/** Merge a live tick into the candle list (in place). Late ticks for older buckets are ignored. */
export function mergeTick(cs: Candle[], ts: number, ltp: number, tf: string, offsetMs = IST_OFFSET_MS, volDelta = 0): Candle[] {
  const b = bucketStart(ts, tf, offsetMs);
  const last = cs[cs.length - 1];
  if (last && last.t === b) {
    last.h = Math.max(last.h, ltp); last.l = Math.min(last.l, ltp); last.c = ltp; last.v = (last.v ?? 0) + volDelta;
  } else if (!last || b > last.t) {
    cs.push({ t: b, o: ltp, h: ltp, l: ltp, c: ltp, v: volDelta });
    if (cs.length > MAX_CANDLES) cs.splice(0, cs.length - MAX_CANDLES);
  }
  return cs;
}

/** Merge a server-built live candle (may have started mid-bucket) into the list. */
export function mergeCandle(cs: Candle[], c: Candle): Candle[] {
  const last = cs[cs.length - 1];
  if (last && last.t === c.t) {
    last.h = Math.max(last.h, c.h); last.l = Math.min(last.l, c.l); last.c = c.c;
    if (c.v !== undefined) last.v = Math.max(last.v ?? 0, c.v);
    if (c.oi !== undefined && c.oi !== null) last.oi = c.oi;
  } else if (!last || c.t > last.t) {
    cs.push({ ...c });
    if (cs.length > MAX_CANDLES) cs.splice(0, cs.length - MAX_CANDLES);
  }
  return cs;
}

export function fromColumnar(j: { t: number[]; o: number[]; h: number[]; l: number[]; c: number[]; v: number[]; oi: (number | null)[] }): Candle[] {
  return j.t.map((t, i) => ({ t, o: j.o[i], h: j.h[i], l: j.l[i], c: j.c[i], v: j.v[i], oi: j.oi[i] }));
}

/** Prepend an older page; keeps the 5,000 cap by dropping from the far end. */
export function prepend(cs: Candle[], older: Candle[]): Candle[] {
  const first = cs[0]?.t ?? Infinity;
  const merged = [...older.filter((c) => c.t < first), ...cs];
  return merged.length > MAX_CANDLES ? merged.slice(0, MAX_CANDLES) : merged;
}

// ---------------------------------------------------------------- indicators
export function sma(vals: number[], n: number): (number | null)[] {
  const out: (number | null)[] = []; let s = 0;
  vals.forEach((v, i) => { s += v; if (i >= n) s -= vals[i - n]; out.push(i >= n - 1 ? s / n : null); });
  return out;
}

export function ema(vals: number[], n: number): (number | null)[] {
  const k = 2 / (n + 1); let e: number | null = null;
  return vals.map((v, i) => {
    if (i < n - 1) return null;
    if (e === null) { e = vals.slice(0, n).reduce((a, b) => a + b, 0) / n; return e; }
    e = v * k + e * (1 - k); return e;
  });
}

/** Wilder RSI. */
export function rsi(vals: number[], n = 14): (number | null)[] {
  const out: (number | null)[] = new Array(vals.length).fill(null);
  if (vals.length <= n) return out;
  let g = 0, l = 0;
  for (let i = 1; i <= n; i++) { const d = vals[i] - vals[i - 1]; if (d > 0) g += d; else l -= d; }
  g /= n; l /= n;
  const val = () => (l === 0 ? 100 : 100 - 100 / (1 + g / l));
  out[n] = val();
  for (let i = n + 1; i < vals.length; i++) {
    const d = vals[i] - vals[i - 1];
    g = (g * (n - 1) + Math.max(d, 0)) / n;
    l = (l * (n - 1) + Math.max(-d, 0)) / n;
    out[i] = val();
  }
  return out;
}

export function bollinger(vals: number[], n = 20, k = 2): { mid: (number | null)[]; up: (number | null)[]; lo: (number | null)[] } {
  const mid = sma(vals, n);
  const up: (number | null)[] = [], lo: (number | null)[] = [];
  vals.forEach((_, i) => {
    const m = mid[i];
    if (m === null) { up.push(null); lo.push(null); return; }
    const w = vals.slice(i - n + 1, i + 1);
    const sd = Math.sqrt(w.reduce((a, b) => a + (b - m) ** 2, 0) / n);
    up.push(m + k * sd); lo.push(m - k * sd);
  });
  return { mid, up, lo };
}

/** Session VWAP, reset at each day boundary (IST for India, UTC for crypto). */
export function vwap(cs: Candle[], offsetMs = IST_OFFSET_MS): (number | null)[] {
  let day = -1, pv = 0, vol = 0;
  return cs.map((c) => {
    const d = Math.floor((c.t + offsetMs) / 86_400_000);
    if (d !== day) { day = d; pv = 0; vol = 0; }
    const v = c.v ?? 0; pv += ((c.h + c.l + c.c) / 3) * v; vol += v;
    return vol ? pv / vol : null;
  });
}
