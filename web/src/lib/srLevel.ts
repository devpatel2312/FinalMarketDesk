/** What a support/resistance level shows on screen (docs/SR_SPEC.md sections 1-2):
 *  the strike, ONE metric label (OI / VOL / OI+VOL) and ONE percentage:
 *    WTT (incl. shift up + WTT)   -> the challenger ABOVE the level, e.g. "82% @ 25,900"
 *    WTB (incl. shift down + WTB) -> the challenger BELOW the level
 *    STRONG / plain shift         -> the closest any other strike gets (how far from the 75% line)
 *  The raw OI / volume numbers only appear in the hover tooltip. */
export interface LevelInput {
  strike: number | null;
  label: "OI" | "VOL" | "OI+VOL";
  value: number;
  other: { label: string; value: number };
  pending?: number | null;
  lean?: string;
  state?: { code: string };
  up_strike?: number | null; up_pct?: number;
  down_strike?: number | null; down_pct?: number;
}

export interface LevelView {
  strike: string; label: string;
  pct: string; pctStrike: string | null; pctKind: "above" | "below" | "top challenger" | null;
  tooltip: string; pending: string | null;
}

export function levelPct(l: LevelInput): { pct: number; strike: number | null; kind: LevelView["pctKind"] } {
  const up = { pct: l.up_pct ?? 0, strike: l.up_strike ?? null };
  const dn = { pct: l.down_pct ?? 0, strike: l.down_strike ?? null };
  const code = l.state?.code ?? "";
  if (code.endsWith("_WTT") || (!code && l.lean === "WTT")) return { ...up, kind: "above" };
  if (code.endsWith("_WTB") || (!code && l.lean === "WTB")) return { ...dn, kind: "below" };
  const top = up.pct >= dn.pct ? up : dn;                       // STRONG / plain shift: closest challenger
  return { ...top, kind: top.strike === null ? null : "top challenger" };
}

export function levelView(l: LevelInput | null | undefined, fmt: (n: number) => string): LevelView | null {
  if (!l || l.strike === null || l.strike === undefined) return null;
  const strike = fmt(l.strike);
  const p = levelPct(l);
  return {
    strike,
    label: l.label,
    pct: `${p.pct.toFixed(0)}%`,
    pctStrike: p.strike !== null ? fmt(p.strike) : null,
    pctKind: p.kind,
    tooltip: `${l.label} ${fmt(l.value)} at ${strike} · ${l.other.label}: ${fmt(l.other.value)}`
      + (p.strike !== null ? ` · ${p.kind}: ${fmt(p.strike)} at ${p.pct.toFixed(1)}% of the level` : ""),
    pending: l.pending !== null && l.pending !== undefined && l.pending !== l.strike ? fmt(l.pending) : null,
  };
}
