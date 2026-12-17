// Algo signals for the order-flow chart (app/algo_live.py): markers on the candles and one line of status.
import type { SeriesMarker, Time } from "lightweight-charts";

export interface AlgoTrade {
  side: "TOP" | "BOTTOM"; action: "BUY" | "SELL"; line: number; entry_time: number; entry: number; target: number;
  exit_time: number; exit: number; result: "TARGET" | "FAILED" | "DAY END" | "OPEN"; points: number;
}
export interface AlgoNote { side: "TOP" | "BOTTOM"; time: number; line: number; beyond: number; outcome: string }
export interface AlgoSignals { trades: AlgoTrade[]; notes: AlgoNote[]; history: { state: string; error: string | null } | null; until: number | null }

export const BUY = "#15803d", SELL = "#dc2626", NEUTRAL = "#64748b";
const fmt = (v: number) => v.toLocaleString("en-IN", { maximumFractionDigits: 2 });
const pts = (v: number) => `${v > 0 ? "+" : v < 0 ? "\u2212" : ""}${fmt(Math.abs(v))}`;

/** Markers in time order. `at` gives the chart time of the candle that contains a moment. */
export function signalMarkers(s: AlgoSignals | null | undefined, at: (ms: number) => Time, dark = false): SeriesMarker<Time>[] {
  if (!s) return [];
  const up = dark ? "#4ade80" : BUY, down = dark ? "#f87171" : SELL, flat = dark ? "#cbd5e1" : NEUTRAL;      // readable on the chart background
  const out: { t: number; m: SeriesMarker<Time> }[] = [];
  for (const x of s.trades) {
    const buy = x.action === "BUY";
    out.push({ t: x.entry_time, m: { time: at(x.entry_time), position: buy ? "belowBar" : "aboveBar", shape: buy ? "arrowUp" : "arrowDown",
      color: buy ? up : down, size: 2, text: `${x.action} ${fmt(x.entry)}` } });
    if (x.result === "OPEN") continue;
    const name = x.result === "TARGET" ? "Target" : x.result === "FAILED" ? "Failed" : "Day end";
    out.push({ t: x.exit_time, m: { time: at(x.exit_time), position: buy ? "aboveBar" : "belowBar", shape: "circle",
      color: x.points > 0 ? up : x.points < 0 ? down : flat, size: 1, text: `${name} ${pts(x.points)}` } });
  }
  return out.sort((a, b) => a.t - b.t).map((x) => x.m);
}

/** What the algo is doing now. */
export function signalStatus(s: AlgoSignals | null | undefined): { text: string; tone: "buy" | "sell" | "flat" } {
  if (!s) return { text: "Algo: loading\u2026", tone: "flat" };
  if (s.history?.state === "running") return { text: "Algo: loading the day so far\u2026", tone: "flat" };
  if (s.history?.state === "error" && s.until === null) return { text: "Algo: no data for this session", tone: "flat" };
  const t = s.trades[s.trades.length - 1];
  if (t?.result === "OPEN") return { text: `${t.action} from ${fmt(t.entry)} \u2192 target ${fmt(t.target)} \u00b7 now ${pts(t.points)}`, tone: t.action === "BUY" ? "buy" : "sell" };
  const n = s.notes[s.notes.length - 1];
  if (n?.outcome === "WATCHING") return { text: `Touched expected ${n.side.toLowerCase()} ${fmt(n.line)}: waiting for a close back ${n.side === "TOP" ? "below" : "above"}`, tone: "flat" };
  return { text: "Algo: waiting for an expected line", tone: "flat" };
}
