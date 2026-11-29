/** Footer totals: sums for quantity columns, averages (labelled "avg") for IV / % / greek columns. */
export type Agg = "sum" | "avg";

export function aggregate(values: (number | null | undefined)[], agg: Agg): number | null {
  const v = values.filter((x): x is number => x !== null && x !== undefined && Number.isFinite(x));
  if (!v.length) return null;
  const s = v.reduce((a, b) => a + b, 0);
  return agg === "sum" ? s : s / v.length;
}

export function netOiChange(ceOiChg: number | null, peOiChg: number | null): number {
  return (peOiChg ?? 0) - (ceOiChg ?? 0);
}
