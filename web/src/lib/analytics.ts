/** Frontend formatter for /api/analytics values.
 *  PROPRIETARY FORMULAS TO SUPPLY live in app/analytics.py (scenario_banner, wtt_wtb, weak_towards). Until supplied the server returns placeholders; these helpers render them
 *  neutrally so the layout stays intact. */
export function fmtWeak(v: string | null | undefined): string {
  return v === "top" ? "weak towards top" : v === "bottom" ? "weak towards bottom" : "weak towards —";
}

export function fmtPill(v: number | null | undefined): string {
  return v === null || v === undefined ? "—" : `${v.toFixed(2)}%`;
}

export function isPlaceholder(text: string | null | undefined): boolean {
  return !text || text.includes("formula to supply");
}
