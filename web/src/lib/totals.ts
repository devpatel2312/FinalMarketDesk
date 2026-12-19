/** Footer totals: sums for quantity columns, averages (labelled "avg") for prices / IV / % / greeks,
 *  the latest value (labelled "latest") for time columns. */
import type { Row } from "./types";

export type Agg = "sum" | "avg" | "latest";

export const AGG_LABEL: Record<Agg, string> = { sum: "", avg: "avg", latest: "latest" };

export function aggregate(values: (number | null | undefined)[], agg: Agg): number | null {
  const v = values.filter((x): x is number => x !== null && x !== undefined && Number.isFinite(x));
  if (!v.length) return null;
  if (agg === "latest") return Math.max(...v);
  const s = v.reduce((a, b) => a + b, 0);
  return agg === "sum" ? s : s / v.length;
}

/** PE total - CE total of Delta Wtd OI: above zero, puts weigh more. */
export function dwDiffOf(rows: Row[]): number | null {
  const sum = (side: "ce" | "pe") => aggregate(rows.map((r) => (r[side] as Record<string, unknown> | null)?.dw_oi as number | undefined), "sum");
  const ce = sum("ce"), pe = sum("pe");
  return ce === null || pe === null ? null : pe - ce;
}

export function netOiChange(ceOiChg: number | null, peOiChg: number | null): number {
  return (peOiChg ?? 0) - (ceOiChg ?? 0);
}
