// The events + last expiry lines algo (app/algos/expiry_lines.py): its settings, and the trades of a test report.
import type { SREvent } from "./sr";
import { describe } from "./srEvents";

type Ev = Pick<SREvent, "state" | "origin">;
/** A touched line, and the events at that moment. */
export interface AlgoTouch { action: "BUY" | "SELL"; line: number; support: Ev; resistance: Ev }
export interface AlgoTrade extends AlgoTouch {
  entry_time: number; entry: number; target: number; stop: number | null;
  exit_time: number; exit: number; result: "TARGET" | "STOP" | "EVENT" | "DAY END" | "OPEN"; points: number; best: number; worst: number;
}
export interface AlgoNote extends AlgoTouch { time: number; reason: "EVENTS" | "BLOOD BATH" | "BULL RUN" | "NO TARGET" | "JUMPED" | "NEAR RESISTANCE" | "FAR FROM RESISTANCE" | "NEAR SUPPORT" | "NEARER RESISTANCE" | "NEARER SUPPORT" }

export const RESULT = { TARGET: "Target", STOP: "Stop loss", EVENT: "Event turned", "DAY END": "Day end", OPEN: "Open" } as const;
/** "Sup (Strong) Shifted from Bottom (Bull Run) / Strong Res (Slightly Bearish)" */
export function eventsText(x: Pick<AlgoTouch, "support" | "resistance">): string {
  return (["S", "R"] as const).map((side) => { const d = describe({ side, ...(side === "S" ? x.support : x.resistance) }); return `${d.name} (${d.signal})`; }).join(" / ");
}

// ---------------------------------------------------------------- which events count
export type EventId = string;                        // "S_WTT", "R_TOP_STRONG": the same ids as on the server
export type Use = "bullish" | "bearish" | "unused";
export interface AlgoEvent extends Pick<SREvent, "side" | "state" | "origin"> { id: EventId }
export const ALGO_EVENTS: AlgoEvent[] = (["S", "R"] as const).flatMap((side) => ([null, "BOTTOM", "TOP"] as const).flatMap((origin) =>
  (["SHIFT", "STRONG", "WTT", "WTB"] as const).filter((state) => origin || state !== "SHIFT")
    .map((state) => ({ id: `${side}_${origin ? `${origin}_` : ""}${state}`, side, state, origin }))));

export interface EventLists { bullish: EventId[]; bearish: EventId[] }
export const DEFAULT_EVENTS: EventLists = {
  bullish: ALGO_EVENTS.filter((e) => describe(e).up).map((e) => e.id), bearish: ALGO_EVENTS.filter((e) => !describe(e).up).map((e) => e.id) };
export const useOf = (l: EventLists, id: EventId): Use => (l.bullish.includes(id) ? "bullish" : l.bearish.includes(id) ? "bearish" : "unused");
/** The lists after an event was dropped on `to`. */
export function moveEvent(l: EventLists, id: EventId, to: Use): EventLists {
  if (!ALGO_EVENTS.some((e) => e.id === id)) return { bullish: l.bullish, bearish: l.bearish };
  const out = { bullish: l.bullish.filter((x) => x !== id), bearish: l.bearish.filter((x) => x !== id) };
  if (to !== "unused") out[to].push(id);
  return out;
}

// ---------------------------------------------------------------- settings
/** Kept per instrument: points and market hours differ. */
export interface AlgoPlan { target_points: number; stop_points: number; near_points: number; from_time: string; to_time: string }
export interface AlgoRules extends EventLists { check: "both" | "side" | "guard"; exit_on_event: boolean; use_new: boolean; new_minutes: number }
export const DEFAULT_RULES: AlgoRules = { check: "both", exit_on_event: false, use_new: false, new_minutes: 5, ...DEFAULT_EVENTS };
/** What "near a strike" means at first: half the gap between two strikes. Others start with 0: the two strikes are compared. */
const NEAR: Record<string, number> = { NIFTY: 25, FINNIFTY: 25, BANKNIFTY: 50, SENSEX: 50, CRUDEOIL: 25, NATURALGAS: 2.5 };
export const planOf = (saved: Partial<AlgoPlan> | undefined, mcx: boolean, symbol = ""): AlgoPlan => ({
  near_points: saved?.near_points ?? NEAR[symbol] ?? 0,
  target_points: saved?.target_points ?? 0, stop_points: saved?.stop_points ?? 0,
  from_time: saved?.from_time ?? (mcx ? "09:05" : "09:20"), to_time: saved?.to_time ?? (mcx ? "23:15" : "15:15") });

/** What stops a test from making sense, or null. */
export function problem(rules: AlgoRules, plan: AlgoPlan): string | null {
  if (plan.from_time >= plan.to_time) return "The start time must be before the end time.";
  const has = (use: "bullish" | "bearish", side: string) => rules[use].some((id) => id.startsWith(side));
  const can = (use: "bullish" | "bearish", own: string, other: string) => has(use, own) && (rules.check !== "both" || has(use, other));
  if (rules.use_new) return null;                    // a not used event may still count while it is new
  if (!can("bullish", "S", "R") && !can("bearish", "R", "S"))
    return rules.check === "both" ? "No trade is possible: a list needs at least one support and one resistance event." : "No trade is possible: add a bullish support event or a bearish resistance event.";
  return null;
}
