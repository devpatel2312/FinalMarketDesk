/** Build a chain view for one historical frame from /api/history/chain data (client side). */
import type { Chain, Leg, Row } from "./types";

const FIELDS = ["ltp", "oi", "iv", "delta", "gamma", "theta", "vega"];

/** Columnar series from /api/history/chain: {t: number[], ltp: number[], oi: number[], ...} */
export type ColSeries = { t: number[]; [field: string]: (number | null)[] };

/** Last value at or before t (forward fill), as {field: value}. */
export function valueAt(s: ColSeries | undefined, t: number): Record<string, number | null> | null {
  if (!s || !s.t?.length) return null;
  let lo = 0, hi = s.t.length - 1, ans = -1;
  while (lo <= hi) { const m = (lo + hi) >> 1; if (s.t[m] <= t) { ans = m; lo = m + 1; } else hi = m - 1; }
  if (ans < 0) return null;
  const out: Record<string, number | null> = {};
  for (const k in s) if (k !== "t") out[k] = s[k][ans];
  return out;
}

function changes(cur: any, base: any) {
  if (!base) return null;
  const out: Record<string, number | null> = {};
  for (const k of FIELDS) {
    const c = cur?.[k], b = base?.[k];
    out[k] = c === null || c === undefined || b === null || b === undefined ? null : c - b;
    out[k + "_pct"] = out[k] === null || !b ? null : (out[k]! / Math.abs(b)) * 100;
  }
  return out;
}

export function maxPain(rows: Row[]): number | null {
  let best: number | null = null, bestK: number | null = null;
  for (const k of rows.map((r) => r.strike)) {
    let pain = 0;
    for (const r of rows) pain += (r.ce?.oi ?? 0) * Math.max(0, k - r.strike) + (r.pe?.oi ?? 0) * Math.max(0, r.strike - k);
    if (best === null || pain < best) { best = pain; bestK = k; }
  }
  return bestK;
}

export function frameChain(h: any, t: number): Chain {
  const spotV = valueAt(h.spot, t)?.ltp ?? null;
  const byK = new Map<number, Row>();
  for (const c of h.contracts) {
    const v: any = valueAt(h.series[c.id], t);
    const r = byK.get(c.strike) ?? { strike: c.strike, ce: null, pe: null };
    if (v) {
      const a = h.anchors?.[c.id] ?? {};
      const prevOi = a.prev_close?.oi, prevLtp = a.prev_close?.ltp;
      const intr = spotV === null ? null : c.type === "CE" ? Math.max(0, spotV - c.strike) : Math.max(0, c.strike - spotV);
      const leg: Leg = {
        id: c.id, ltp: v.ltp ?? null, volume: v.volume ?? null, oi: v.oi ?? null, bid: v.bid ?? null, ask: v.ask ?? null,
        bq: null, aq: null, iv: v.iv ?? null, delta: v.delta ?? null, gamma: v.gamma ?? null, theta: v.theta ?? null, vega: v.vega ?? null,
        oi_chg: v.oi != null && prevOi ? v.oi - prevOi : null, oi_chg_pct: v.oi != null && prevOi ? ((v.oi - prevOi) / prevOi) * 100 : null,
        chg: v.ltp != null && prevLtp ? v.ltp - prevLtp : null, chg_pct: v.ltp != null && prevLtp ? ((v.ltp - prevLtp) / prevLtp) * 100 : null,
        intrinsic: intr, time_value: intr === null || v.ltp === undefined ? null : v.ltp - intr,
        chg_from_open: changes(v, a.day_open), chg_from_prev: changes(v, a.prev_close),
        prev_close: a.prev_close ?? null, day_open: a.day_open ?? null,
      };
      if (c.type === "CE") r.ce = leg; else r.pe = leg;
    }
    byK.set(c.strike, r);
  }
  const rows = [...byK.values()].sort((a, b) => a.strike - b.strike);
  const atm = spotV === null || !rows.length ? null : rows.reduce((b, r) => (Math.abs(r.strike - spotV) < Math.abs(b.strike - spotV) ? r : b)).strike;
  const sum = (side: "ce" | "pe", k: keyof Leg) => rows.reduce((a, r) => a + (((r[side] as any)?.[k] as number) ?? 0), 0);
  const ceOi = sum("ce", "oi"), peOi = sum("pe", "oi");
  const res = rows.reduce<Row | null>((b, r) => ((r.ce?.oi ?? 0) > (b?.ce?.oi ?? 0) ? r : b), null);
  const sup = rows.reduce<Row | null>((b, r) => ((r.pe?.oi ?? 0) > (b?.pe?.oi ?? 0) ? r : b), null);
  return {
    symbol: h.symbol, expiry: h.expiry, spot: spotV, future: null, spot_id: null, future_id: null, basis: "spot", basis_price: spotV,
    atm, lot_size: h.contracts[0]?.lot ?? 1, rows, ts: t,
    totals: { pe_ce_oi_chg: sum("pe", "oi_chg") - sum("ce", "oi_chg"), pcr: ceOi ? peOi / ceOi : null },
    oi_weighted: null,
    analytics: { max_pain: maxPain(rows), pcr: ceOi ? peOi / ceOi : null, pcr_volume: null, pcr_by_strike: [], support: sup?.strike ?? null,
      resistance: res?.strike ?? null, support_oi: 0, resistance_oi: 0, scenario: "", wtt: null, wtb: null, weak_towards: null, stubs: [] },
  };
}
