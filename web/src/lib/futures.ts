/** Futures row (TASK 4): GET /api/futures/summary + the pure formatting used by the chips. */
import { useQuery } from "@tanstack/react-query";
import { fmtNum } from "../components/chain/ChainTable";
import { api } from "./api";

export type FutureRow = {
  id: string; label: string; kind: "future" | "perp"; expiry: string | null; days_to_expiry: number | null; lot_size: number;
  price: number | null; change: number | null; change_pct: number | null;
  basis_points: number | null; basis_pct: number | null; last_tick_ts: number | null;
  missing: string | null; basis_missing: string | null;
};
export type SpotRow = { id: string; kind: string; price: number | null; change: number | null; change_pct: number | null; last_tick_ts: number | null; missing: string | null };
export type FuturesSummary = { symbol: string; crypto: boolean; market_open: boolean; server_ts: number; spot: SpotRow | null; futures: FutureRow[] };

export function useFuturesSummary(symbol: string) {
  return useQuery({
    queryKey: ["futures-summary", symbol],
    queryFn: () => api<FuturesSummary>(`/api/futures/summary?symbol=${encodeURIComponent(symbol)}`),
    enabled: !!symbol, refetchInterval: 1000, retry: 1, placeholderData: (prev) => (prev?.symbol === symbol ? prev : undefined),
  });
}

export type Grouping = "indian" | "intl";
const sign = (v: number) => (v > 0 ? "+" : v < 0 ? "−" : "±");

/** "+130.00" / "−50.25" / "±0.00" - always signed so premium vs discount reads without colour. */
export function signed(v: number | null, decimals: number, grouping: Grouping): string {
  if (v === null || v === undefined) return "--";
  return sign(v) + fmtNum(Math.abs(v), decimals, grouping);
}

export function signedPct(v: number | null): string {
  if (v === null || v === undefined) return "--";
  return `${sign(v)}${Math.abs(v).toFixed(2)}%`;
}

/** premium (future above the index) is green, discount red, exactly equal neutral */
export function basisTone(points: number | null): "up" | "down" | "flat" | "none" {
  if (points === null || points === undefined) return "none";
  return points > 0 ? "up" : points < 0 ? "down" : "flat";
}

const REASON: Record<string, string> = {
  "not subscribed": "Not subscribed: this contract is not in the recorder's subscription universe",
  "market closed": "Market closed: no trade received since the feed started",
  "no tick yet": "No tick yet: subscribed, waiting for the first trade",
  "no index/spot price": "No index/spot price yet, so the difference cannot be computed",
};
export const reasonText = (r: string | null | undefined) => (r ? REASON[r] ?? r : "");

export function dteText(f: Pick<FutureRow, "kind" | "days_to_expiry">): string {
  if (f.kind === "perp" || f.days_to_expiry === null) return "perpetual";
  return f.days_to_expiry === 0 ? "expires today" : `${f.days_to_expiry}d`;
}

/** Everything a chip shows, as strings (unit-tested). */
export function chipView(f: FutureRow, grouping: Grouping, decimals = 2) {
  const tone = basisTone(f.basis_points);
  return {
    label: f.label,
    price: f.price === null ? "--" : fmtNum(f.price, decimals, grouping),
    priceTitle: f.price === null ? reasonText(f.missing) : undefined,
    change: f.change === null ? "--" : `${signed(f.change, decimals, grouping)} (${signedPct(f.change_pct)})`,
    changeTone: f.change === null ? "none" : basisTone(f.change),
    basis: f.basis_points === null ? "--" : signed(f.basis_points, decimals, grouping),
    basisPct: f.basis_pct === null ? "" : signedPct(f.basis_pct),
    basisTitle: f.basis_points === null ? reasonText(f.basis_missing)
      : `${f.label} − index = ${signed(f.basis_points, decimals, grouping)} (${signedPct(f.basis_pct)}): ${tone === "up" ? "premium" : tone === "down" ? "discount" : "at par"}`,
    tone,
    dte: dteText(f),
  };
}
