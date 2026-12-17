/** Column registry for the option chain (TASK 5).
 *
 *  Built from lib/fields.json - the same catalogue the backend uses to map every raw Nubra
 *  payload field (app/fields.py) - so the Columns panel lists every field the feeds deliver. Fields a
 *  feed adds later reach the chain leg as nubra_* and are picked up by `discoverColumns`
 *  (group "Other") without code changes.
 *
 *  Each column: display label, type (price | quantity | percent | greek | time), formatter (Indian
 *  grouping for the India chain), footer aggregate (sum for quantities, average for prices / ratios,
 *  latest for times - labelled) and highlight participation (every numeric column). Fields Nubra sends, plus
 *  two the server calculates (app/chain.py with_custom); nothing is computed in the browser. */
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

function make(f: { key: string; label: string; type: string; group: string; decimals?: number; agg?: string; signed?: boolean; grouping?: boolean; derived?: string }): ColDef {
  const kind = f.type as Kind;
  const agg = f.agg === "none" ? null : ((f.agg as Agg) ?? AGG[kind]);
  return {
    id: f.key, label: f.label, kind, group: f.group, decimals: f.decimals ?? DECIMALS[kind], agg,
    highlight: kind !== "time" && agg !== null, signed: f.signed, grouping: f.grouping, hint: f.derived,
    get: (l) => field(l, f.key),
  };
}

export const COLUMNS: ColDef[] = catalog.fields.map(make);
export const COL: Record<string, ColDef> = Object.fromEntries(COLUMNS.map((c) => [c.id, c]));

/** leg keys that are structure / anchor records, never columns */
const NOT_COLUMNS = new Set(["id", "strike", "ts_received"]);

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
  const m = key.match(/^(nubra)_(.+)$/);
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
/** Call side, outward -> strike; puts mirror: CE Volume | OI | Delta Wtd OI | Custom Delta | LTP | Strike | mirrored puts */
export const DEFAULT_COLUMNS = ["volume", "oi", "dw_oi", "custom_delta", "ltp"];

/** Saved columns from before the two calculated columns existed: they are added once, next to OI and LTP. */
export function addCalculated(ids: string[]): string[] {
  const out = ids.filter((c) => c !== "dw_oi" && c !== "custom_delta");
  const oi = out.indexOf("oi"), at = oi < 0 ? Math.max(0, out.length - 1) : oi + 1;
  return [...out.slice(0, at), "dw_oi", "custom_delta", ...out.slice(at)];
}

export const BUILTIN_PRESETS: { id: string; name: string; columns: string[] }[] = [
  { id: "builtin:default", name: "Default", columns: DEFAULT_COLUMNS },
  { id: "builtin:greeks", name: "Greeks", columns: ["iv", "delta", "gamma", "theta", "vega"] },
];

/** Saved column ids that no longer exist (derived / change columns of older versions) are dropped. */
export function migrateColumns(ids: string[]): string[] {
  return [...new Set(ids.filter((c) => COL[c] || /^nubra_/.test(c)))];
}
