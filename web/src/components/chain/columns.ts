import type { Baseline } from "../../lib/store";
import type { Analytics, Leg } from "../../lib/types";
import type { Agg } from "../../lib/totals";

export type Kind = "qty" | "price" | "pct" | "greek";

export interface ColDef {
  id: string;
  label: string;
  kind: Kind;
  decimals: number;
  agg: Agg | null;
  highlight: boolean;          // participates in blue/yellow max highlighting + % of max line
  signed?: boolean;            // green/red text
  get: (leg: Leg | null, ctx: Ctx) => number | string | null;
  group: "Price" | "Activity" | "Greeks" | "Greek change" | "Value";
}

export interface Ctx { strike: number; side: "ce" | "pe"; baseline: Baseline; analytics: Analytics | null }

const base = (l: Leg | null, c: Ctx) => (c.baseline === "open" ? l?.chg_from_open : l?.chg_from_prev) ?? null;
const n = (v: any) => (typeof v === "number" && Number.isFinite(v) ? v : null);

export const COLUMNS: ColDef[] = [
  { id: "ltp", label: "LTP", kind: "price", decimals: 2, agg: null, highlight: false, group: "Price", get: (l) => n(l?.ltp) },
  { id: "chg", label: "Chg", kind: "price", decimals: 2, agg: null, highlight: false, signed: true, group: "Price", get: (l) => n(l?.chg) },
  { id: "chg_pct", label: "Chg %", kind: "pct", decimals: 2, agg: "avg", highlight: false, signed: true, group: "Price", get: (l) => n(l?.chg_pct) },
  { id: "bid", label: "Bid", kind: "price", decimals: 2, agg: null, highlight: false, group: "Price", get: (l) => n(l?.bid) },
  { id: "ask", label: "Ask", kind: "price", decimals: 2, agg: null, highlight: false, group: "Price", get: (l) => n(l?.ask) },
  { id: "bq", label: "Bid Qty", kind: "qty", decimals: 0, agg: "sum", highlight: true, group: "Price", get: (l) => n(l?.bq) },
  { id: "aq", label: "Ask Qty", kind: "qty", decimals: 0, agg: "sum", highlight: true, group: "Price", get: (l) => n(l?.aq) },
  { id: "volume", label: "Volume", kind: "qty", decimals: 0, agg: "sum", highlight: true, group: "Activity", get: (l) => n(l?.volume) },
  { id: "oi", label: "OI", kind: "qty", decimals: 0, agg: "sum", highlight: true, group: "Activity", get: (l) => n(l?.oi) },
  { id: "oi_chg", label: "OI Chg", kind: "qty", decimals: 0, agg: "sum", highlight: true, signed: true, group: "Activity", get: (l) => n(l?.oi_chg) },
  { id: "oi_chg_pct", label: "OI Chg %", kind: "pct", decimals: 2, agg: "avg", highlight: false, signed: true, group: "Activity", get: (l) => n(l?.oi_chg_pct) },
  { id: "iv", label: "IV", kind: "greek", decimals: 2, agg: "avg", highlight: false, group: "Greeks", get: (l) => n(l?.iv) },
  { id: "delta", label: "Delta", kind: "greek", decimals: 4, agg: "avg", highlight: false, group: "Greeks", get: (l) => n(l?.delta) },
  { id: "gamma", label: "Gamma", kind: "greek", decimals: 5, agg: "avg", highlight: false, group: "Greeks", get: (l) => n(l?.gamma) },
  { id: "theta", label: "Theta", kind: "greek", decimals: 2, agg: "avg", highlight: false, group: "Greeks", get: (l) => n(l?.theta) },
  { id: "vega", label: "Vega", kind: "greek", decimals: 2, agg: "avg", highlight: false, group: "Greeks", get: (l) => n(l?.vega) },
  { id: "d_ltp", label: "dLTP", kind: "price", decimals: 2, agg: null, highlight: false, signed: true, group: "Greek change", get: (l, c) => n(base(l, c)?.ltp) },
  { id: "d_oi", label: "dOI", kind: "qty", decimals: 0, agg: "sum", highlight: true, signed: true, group: "Greek change", get: (l, c) => n(base(l, c)?.oi) },
  { id: "d_iv", label: "dIV", kind: "greek", decimals: 2, agg: "avg", highlight: false, signed: true, group: "Greek change", get: (l, c) => n(base(l, c)?.iv) },
  { id: "d_delta", label: "dDelta", kind: "greek", decimals: 4, agg: "avg", highlight: false, signed: true, group: "Greek change", get: (l, c) => n(base(l, c)?.delta) },
  { id: "d_gamma", label: "dGamma", kind: "greek", decimals: 5, agg: "avg", highlight: false, signed: true, group: "Greek change", get: (l, c) => n(base(l, c)?.gamma) },
  { id: "d_theta", label: "dTheta", kind: "greek", decimals: 2, agg: "avg", highlight: false, signed: true, group: "Greek change", get: (l, c) => n(base(l, c)?.theta) },
  { id: "d_vega", label: "dVega", kind: "greek", decimals: 2, agg: "avg", highlight: false, signed: true, group: "Greek change", get: (l, c) => n(base(l, c)?.vega) },
  { id: "intrinsic", label: "Intrinsic", kind: "price", decimals: 2, agg: null, highlight: false, group: "Value", get: (l) => n(l?.intrinsic) },
  { id: "time_value", label: "Time Val", kind: "price", decimals: 2, agg: "sum", highlight: true, group: "Value", get: (l) => n(l?.time_value) },
];

export const COL = Object.fromEntries(COLUMNS.map((c) => [c.id, c]));

export const PRESETS: Record<string, { label: string; columns: string[]; strikes?: number }> = {
  default: { label: "Default", columns: ["delta", "iv", "oi_chg", "oi", "volume"] },
  scalper: { label: "Scalper", columns: ["ltp", "chg", "volume", "bid", "ask"], strikes: 5 },
  ivtv: { label: "I.V./T.V.", columns: ["ltp", "iv", "intrinsic", "time_value"] },
  greeks: { label: "Greeks", columns: ["delta", "gamma", "theta", "vega", "d_iv", "d_delta", "d_theta", "d_vega"] },
};

export const GREEK_CHANGE = new Set(["d_iv", "d_delta", "d_gamma", "d_theta", "d_vega"]);
