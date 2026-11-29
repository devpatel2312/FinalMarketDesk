/** Column highlight rules for the option chain.
 *  - The highest value in a column -> "max" (solid blue, white bold, shows 100.00%)
 *  - Values >= threshold% of the column max -> "near" (yellow)
 *  - Blue beats yellow. Percent-of-max uses absolute values so negative columns (OI Chg) work.
 */
export type Mark = "max" | "near" | null;

export interface ColumnStats { max: number; maxIndex: number }

export function columnStats(values: (number | null | undefined)[]): ColumnStats {
  let max = 0, maxIndex = -1;
  values.forEach((v, i) => {
    if (v === null || v === undefined || !Number.isFinite(v)) return;
    const a = Math.abs(v);
    if (a > max) { max = a; maxIndex = i; }
  });
  return { max, maxIndex };
}

export function percentOfMax(v: number | null | undefined, s: ColumnStats): number | null {
  if (v === null || v === undefined || !Number.isFinite(v) || !s.max) return null;
  return (Math.abs(v) / s.max) * 100;
}

export interface HighlightOpts { enabled: boolean; maxOn: boolean; nearOn: boolean; threshold: number }

export function mark(v: number | null | undefined, i: number, s: ColumnStats, o: HighlightOpts): Mark {
  if (!o.enabled || v === null || v === undefined || !s.max) return null;
  if (o.maxOn && i === s.maxIndex) return "max";
  const p = percentOfMax(v, s);
  if (o.nearOn && p !== null && p >= o.threshold) return "near";
  return null;
}

export function clampThreshold(n: number): number {
  if (!Number.isFinite(n)) return 75;
  return Math.min(99, Math.max(50, Math.round(n)));
}
