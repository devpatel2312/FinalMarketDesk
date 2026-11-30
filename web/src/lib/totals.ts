/** Footer totals: sums for quantity columns, averages (labelled "avg") for prices / IV / % / greeks,
 *  the latest value (labelled "latest") for time columns. */
export type Agg = "sum" | "avg" | "latest";

export const AGG_LABEL: Record<Agg, string> = { sum: "", avg: "avg", latest: "latest" };

export function aggregate(values: (number | null | undefined)[], agg: Agg): number | null {
  const v = values.filter((x): x is number => x !== null && x !== undefined && Number.isFinite(x));
  if (!v.length) return null;
  if (agg === "latest") return Math.max(...v);
  const s = v.reduce((a, b) => a + b, 0);
  return agg === "sum" ? s : s / v.length;
}

export function netOiChange(ceOiChg: number | null, peOiChg: number | null): number {
  return (peOiChg ?? 0) - (ceOiChg ?? 0);
}
