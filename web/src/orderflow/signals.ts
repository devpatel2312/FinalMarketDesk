// Algo signals for the order-flow chart (app/algo_live.py): markers on the candles and one line of status.
import type { SeriesMarker, Time } from "lightweight-charts";
import type { SREvent } from "../lib/sr";
import { describe } from "../lib/srEvents";

type Ev = Pick<SREvent, "state" | "origin">;
/** A touched line, and the events at that moment. */
export interface AlgoTouch { action: "BUY" | "SELL"; kind: "LEVEL" | "WEAK" | "EXPECTED"; line: number; support: Ev; resistance: Ev }
export interface AlgoTrade extends AlgoTouch {
  entry_time: number; entry: number; target: number; stop: number | null;
  exit_time: number; exit: number; result: "TARGET" | "STOP" | "EVENT" | "DAY END" | "OPEN"; points: number; best: number; worst: number;
}
export interface AlgoNote extends AlgoTouch { time: number; reason: "EVENTS" | "NO SPACE" }
export interface AlgoSignals {
  trades: AlgoTrade[]; notes: AlgoNote[]; now: { buy: boolean; sell: boolean } | null;
  history: { state: string; error: string | null } | null; until: number | null;
}

export const BUY = "#15803d", SELL = "#dc2626", NEUTRAL = "#64748b";
const fmt = (v: number) => v.toLocaleString("en-IN", { maximumFractionDigits: 2 });
const pts = (v: number) => `${v > 0 ? "+" : v < 0 ? "\u2212" : ""}${fmt(Math.abs(v))}`;

const LINES = { BUY: { LEVEL: "Support", WEAK: "S WTT", EXPECTED: "Expected bottom" }, SELL: { LEVEL: "Resistance", WEAK: "R WTB", EXPECTED: "Expected top" } };
export const lineName = (x: Pick<AlgoTouch, "action" | "kind">) => LINES[x.action][x.kind];
export const RESULT = { TARGET: "Target", STOP: "Stop loss", EVENT: "Event turned", "DAY END": "Day end", OPEN: "Open" } as const;
/** "Sup (Strong) Shifted from Bottom (Bull Run) / Strong Res (Slightly Bearish)" */
export function eventsText(x: Pick<AlgoTouch, "support" | "resistance">): string {
  return (["S", "R"] as const).map((side) => { const d = describe({ side, ...(side === "S" ? x.support : x.resistance) }); return `${d.name} (${d.signal})`; }).join(" / ");
}

/** Markers in time order. `at` gives the chart time of the candle that contains a moment. */
export function signalMarkers(s: AlgoSignals | null | undefined, at: (ms: number) => Time, dark = false): SeriesMarker<Time>[] {
  if (!s) return [];
  const up = dark ? "#4ade80" : BUY, down = dark ? "#f87171" : SELL, flat = dark ? "#cbd5e1" : NEUTRAL;      // readable on the chart background
  const out: { t: number; m: SeriesMarker<Time> }[] = [];
  for (const x of s.trades) {
    const buy = x.action === "BUY";
    out.push({ t: x.entry_time, m: { time: at(x.entry_time), position: buy ? "belowBar" : "aboveBar", shape: buy ? "arrowUp" : "arrowDown",
      color: buy ? up : down, size: 2, text: `${x.action} ${fmt(x.entry)} ${lineName(x)}` } });
    if (x.result === "OPEN") continue;
    out.push({ t: x.exit_time, m: { time: at(x.exit_time), position: buy ? "aboveBar" : "belowBar", shape: "circle",
      color: x.points > 0 ? up : x.points < 0 ? down : flat, size: 1, text: `${RESULT[x.result]} ${pts(x.points)}` } });
  }
  return out.sort((a, b) => a.t - b.t).map((x) => x.m);
}

/** What the algo is doing now. */
export function signalStatus(s: AlgoSignals | null | undefined): { text: string; tone: "buy" | "sell" | "flat" } {
  if (!s) return { text: "Algo: loading\u2026", tone: "flat" };
  if (s.history?.state === "running") return { text: "Algo: loading the day so far\u2026", tone: "flat" };
  if (s.history?.state === "error" && s.until === null) return { text: "Algo: no data for this session", tone: "flat" };
  const t = s.trades[s.trades.length - 1];
  if (t?.result === "OPEN") return { tone: t.action === "BUY" ? "buy" : "sell",
    text: `${t.action} from ${fmt(t.entry)} \u2192 target ${fmt(t.target)}${t.stop === null ? "" : ` \u00b7 stop ${fmt(t.stop)}`} \u00b7 now ${pts(t.points)}` };
  if (!s.now) return { text: "Algo: waiting for support and resistance", tone: "flat" };
  const { buy, sell } = s.now;
  return { text: buy && sell ? "Algo: can buy at support lines and sell at resistance lines" : buy ? "Algo: bullish, waiting for a support line"
    : sell ? "Algo: bearish, waiting for a resistance line" : "Algo: no trade, the events do not agree", tone: "flat" };
}
