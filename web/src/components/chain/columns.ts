/** Column registry for the option chain (TASK 5).
 *
 *  Built from lib/fields.json - the same catalogue the backend uses to map every raw Nubra / Binance
 *  payload field (app/fields.py) - so the Columns panel lists every field the feeds deliver. Fields a
 *  feed adds later reach the chain leg as nubra_* / binance_* and are picked up by `discoverColumns`
 *  (group "Other") without code changes.
 *
 *  Each column: display label, type (price | quantity | percent | greek | time), formatter (Indian
 *  grouping for the India chain), footer aggregate (sum for quantities, average for prices / ratios,
 *  latest for times - labelled) and highlight participation (every numeric column). */
import catalog from "../../lib/fields.json";
import { indian } from "../../lib/format";
import type { Agg } from "../../lib/totals";
import type { Analytics, Leg, Row } from "../../lib/types";

export type Kind = "price" | "quantity" | "percent" | "greek" | "time";
export type Group = (typeof catalog.groups)[number];

export interface ColDef {
  id: string;
  label: string;
  kind: Kind;
  group: string;
  decimals: number;
  agg: Agg | null;             // footer: sum | avg | latest | null (identifiers)
  highlight: boolean;          // blue max / yellow >= threshold % + the "% of max" line
  signed?: boolean;            // green / red text by sign
  grouping?: boolean;          // false: no thousands separators (ids)
  dynamic?: boolean;           // discovered from the live data (not in fields.json)
  hint?: string;
  get: (leg: Leg | null, ctx: Ctx) => number | null;
}

export interface Ctx { strike: number; side: "ce" | "pe"; row: Row | null; basis: number | null; analytics: Analytics | null }

export const GROUPS: string[] = catalog.groups;

const n = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const field = (l: Leg | null, k: string) => n((l as any)?.[k]);

const DECIMALS: Record<Kind, number> = { price: 2, quantity: 0, percent: 2, greek: 4, time: 0 };
const AGG: Record<Kind, Agg> = { price: "avg", quantity: "sum", percent: "avg", greek: "avg", time: "latest" };

/** Columns computed in the browser from other fields of the leg / row. */
const DERIVED: Record<string, ColDef["get"]> = {
  prev_close_px: (l) => field(l, "prev_close_px") ?? n((l as any)?.prev_close?.ltp),
  spread: (l) => { const b = field(l, "bid"), a = field(l, "ask"); return a !== null && b !== null && a > 0 && b > 0 ? a - b : null; },
  spread_pct: (l) => {
    const b = field(l, "bid"), a = field(l, "ask");
    return a !== null && b !== null && a > 0 && b > 0 ? ((a - b) / ((a + b) / 2)) * 100 : null;
  },
  moneyness_pct: (_l, c) => (c.basis ? ((c.strike - c.basis) / c.basis) * 100 : null),
  pcr_strike: (_l, c) => { const pe = field(c.row?.pe ?? null, "oi"), ce = field(c.row?.ce ?? null, "oi"); return pe !== null && ce ? pe / ce : null; },
  premium_lot: (l) => { const p = field(l, "ltp"), lot = field(l, "lot_size"); return p !== null && lot ? p * lot : null; },
  oi_value: (l) => { const p = field(l, "ltp"), oi = field(l, "oi"); return p !== null && oi !== null ? p * oi : null; },
};

function make(f: { key: string; label: string; type: string; group: string; decimals?: number; agg?: string; signed?: boolean; grouping?: boolean; derived?: string }): ColDef {
  const kind = f.type as Kind;
  const agg = f.agg === "none" ? null : ((f.agg as Agg) ?? AGG[kind]);
  return {
    id: f.key, label: f.label, kind, group: f.group, decimals: f.decimals ?? DECIMALS[kind], agg,
    highlight: kind !== "time" && agg !== null, signed: f.signed, grouping: f.grouping, hint: f.derived,
    get: DERIVED[f.key] ?? ((l) => field(l, f.key)),
  };
}

function changeColumns(): ColDef[] {
  const out: ColDef[] = [];
  const labels = Object.fromEntries(catalog.fields.map((f) => [f.key, f.label]));
  for (const [prefix, b] of Object.entries(catalog.changes.baselines)) {
    for (const f of catalog.changes.fields) {
      const kind: Kind = f === "ltp" ? "price" : f === "oi" ? "quantity" : f === "iv" ? "percent" : "greek";
      const dec = f === "gamma" ? 5 : f === "delta" ? 4 : DECIMALS[kind];
      const src = b.source as "chg_from_open" | "chg_from_prev";
      out.push({ id: `${prefix}_${f}`, label: `${labels[f] ?? f} Δ ${b.suffix}`, kind, group: b.group, decimals: dec,
        agg: AGG[kind], highlight: true, signed: true, get: (l) => n(l?.[src]?.[f]), hint: `Change of ${labels[f] ?? f} since the ${prefix === "dopen" ? "day open" : "previous close"}` });
      out.push({ id: `${prefix}_${f}_pct`, label: `${labels[f] ?? f} Δ% ${b.suffix}`, kind: "percent", group: b.group, decimals: 2,
        agg: "avg", highlight: true, signed: true, get: (l) => n(l?.[src]?.[`${f}_pct`]), hint: `% change of ${labels[f] ?? f} since the ${prefix === "dopen" ? "day open" : "previous close"}` });
    }
  }
  return out;
}

export const COLUMNS: ColDef[] = [...catalog.fields.map(make), ...changeColumns()];
export const COL: Record<string, ColDef> = Object.fromEntries(COLUMNS.map((c) => [c.id, c]));

/** leg keys that are structure / anchor records, never columns */
const NOT_COLUMNS = new Set(["id", "strike", "prev_close", "day_open", "chg_from_open", "chg_from_prev", "ts_received"]);

function guessKind(key: string): Kind {
  const k = key.toLowerCase();
  if (/(^|_)(ts|time|timestamp)$/.test(k)) return "time";
  if (/iv|pct|percent|rate/.test(k)) return "percent";
  if (/price|px|ltp|bid|ask|close|open|high|low|limit/.test(k)) return "price";
  if (/delta|gamma|theta|vega|rho/.test(k)) return "greek";
  return "quantity";
}

const ACRONYMS = new Set(["iv", "oi", "ltp", "ltq", "pcp", "usd", "id", "ts", "pcr", "atm", "vwap", "ohlc"]);

/** "nubra_new_field" -> "New Field (nubra)" */
function labelOf(key: string): string {
  const m = key.match(/^(nubra|binance)_(.+)$/);
  const words = (m ? m[2] : key).split("_").filter(Boolean).map((w) => (ACRONYMS.has(w) ? w.toUpperCase() : w[0].toUpperCase() + w.slice(1)));
  return words.join(" ") + (m ? ` (${m[1]})` : "");
}

/** A column for a field that is not in fields.json (a feed added it): shown under "Other". */
export function dynamicColumn(key: string): ColDef {
  const kind = guessKind(key);
  return { id: key, label: labelOf(key), kind, group: "Other", decimals: DECIMALS[kind], agg: AGG[kind],
    highlight: kind !== "time", dynamic: true, hint: "New field from the feed (not in the catalogue yet)", get: (l) => field(l, key) };
}

/** Registered column, or a dynamic one for an unknown (feed-added) key. */
export function colDef(id: string): ColDef | undefined {
  return COL[id] ?? (id && !NOT_COLUMNS.has(id) ? dynamicColumn(id) : undefined);
}

/** Numeric leg fields present in the data that the registry does not know yet. */
export function discoverColumns(rows: Row[]): ColDef[] {
  const seen = new Set<string>();
  for (const r of rows) {
    for (const leg of [r.ce, r.pe]) {
      if (!leg) continue;
      for (const [k, v] of Object.entries(leg)) {
        if (typeof v === "number" && !COL[k] && !NOT_COLUMNS.has(k)) seen.add(k);
      }
    }
  }
  return [...seen].sort().map(dynamicColumn);
}

/** Every column the panel offers for this chain: the registry plus fields discovered in the data. */
export function allColumns(rows: Row[] = []): ColDef[] {
  return [...COLUMNS, ...discoverColumns(rows)];
}

// ---------------------------------------------------------------- formatting
const TIME = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

export function formatValue(d: ColDef, v: number | null, grouping: "indian" | "intl"): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  if (d.kind === "time") return v > 1e11 ? TIME.format(new Date(v)) : "—";
  const sign = d.signed && v > 0 ? "+" : "";
  if (d.kind === "percent") return `${sign}${v.toFixed(d.decimals)}%`;
  if (d.grouping === false) return `${sign}${v.toFixed(d.decimals)}`;
  return sign + (grouping === "indian" ? indian(v, d.decimals)
    : v.toLocaleString("en-US", { minimumFractionDigits: d.decimals, maximumFractionDigits: d.decimals }));
}

// ---------------------------------------------------------------- defaults, presets, migration
/** Call side, outward -> strike; puts mirror: CE OI Chg | CE OI | CE Volume | CE LTP | Strike | PE LTP | PE Volume | PE OI | PE OI Chg */
export const DEFAULT_COLUMNS = ["oi_chg", "oi", "volume", "ltp"];

export const BUILTIN_PRESETS: { id: string; name: string; columns: string[] }[] = [
  { id: "builtin:default", name: "Default", columns: DEFAULT_COLUMNS },
  { id: "builtin:scalper", name: "Scalper", columns: ["ltp", "chg", "volume", "bid", "ask", "spread"] },
  { id: "builtin:ivtv", name: "I.V. / T.V.", columns: ["ltp", "iv", "intrinsic", "time_value"] },
  { id: "builtin:greeks", name: "Greeks", columns: ["delta", "gamma", "theta", "vega", "dopen_iv", "dopen_delta", "dopen_theta", "dopen_vega"] },
  { id: "builtin:depth", name: "Depth", columns: ["oi", "bq", "bid", "ask", "aq", "total_bid_qty", "total_ask_qty", "bid_orders", "ask_orders"] },
];

/** Greek change columns -> the OI-weighted greek-shift line in the footer */
export const GREEK_CHANGE = new Set(COLUMNS.filter((c) => /^(dopen|dprev)_(iv|delta|gamma|theta|vega)$/.test(c.id)).map((c) => c.id));

/** Column ids saved by older versions: d_* followed the "Greek change baseline" setting. */
export function migrateColumns(ids: string[], baseline: "open" | "prev"): string[] {
  const p = baseline === "prev" ? "dprev" : "dopen";
  const out = ids.filter((c) => c !== "s_rev").map((c) => (/^d_(ltp|oi|iv|delta|gamma|theta|vega)$/.test(c) ? `${p}_${c.slice(2)}` : c));
  return [...new Set(out)];
}
