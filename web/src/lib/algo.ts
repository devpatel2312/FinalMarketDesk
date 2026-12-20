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
export interface AlgoNote extends AlgoTouch { time: number; reason: "EVENTS" | "BLOOD BATH" | "BULL RUN" | "NO TARGET" | "SMALL TARGET" | "OI DOWN" | "OI UP" | "OI CHANGE DOWN" | "OI CHANGE UP" | "RESISTANCE WTT RISING" | "RESISTANCE WTB RISING" | "SUPPORT WTT RISING" | "SUPPORT WTB RISING" | "JUMPED" | "ABOVE RESISTANCE" | "BELOW SUPPORT" }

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
export interface AlgoPlan { target_points: number; stop_points: number;
  /** stop loss as a part of the distance to the target, in %; 0 = stop_points */
  stop_pct: number; from_time: string; to_time: string;
  /** traded only when the target is at least so many points away; 0 = every target */
  min_target: number }
export const STOPS = [{ pct: 0, label: "Points" }, { pct: 50, label: "Half of the target" }, { pct: 10, label: "10% of the target" }];
export const MIN_TARGETS = [0, 30, 40, 50, 60, 90];
export interface AlgoRules extends EventLists { check: "both" | "side" | "guard"; exit_on_event: boolean;
  /** minutes a losing trade waits for its entry price after the event turned; 0 = close at once */
  turn_wait: number; use_new: boolean; new_minutes: number; use_old: boolean; old_minutes: number;
  /** buy only below the option chain's resistance strike, sell only above its support strike */
  use_chain: boolean;
  /** no trade while the % of a WTT / WTB strike is higher than so many minutes ago (which ones: RISING on the server) */
  use_trend: boolean; trend_minutes: number;
  /** only the trades that fit where CE and PE OI have moved since so many minutes ago */
  oi_shift: "off" | "oi" | "change" | "both"; shift_minutes: number;
  /** strikes past the price where the events' support and resistance strikes are looked for; 1 = as in the option chain */
  across: number }
export const DEFAULT_RULES: AlgoRules = { check: "both", exit_on_event: false, turn_wait: 0, use_new: false, new_minutes: 5, use_old: false, old_minutes: 30, use_chain: false, use_trend: true, trend_minutes: 30, oi_shift: "off", shift_minutes: 30, across: 1, ...DEFAULT_EVENTS };
/** `target_sizes`: the ticked sizes this setting was before; the smallest one is kept. */
export const planOf = (saved: Partial<AlgoPlan & { target_sizes: number[] }> | undefined, mcx: boolean): AlgoPlan => ({
  target_points: saved?.target_points ?? 0, stop_points: saved?.stop_points ?? 0, stop_pct: saved?.stop_pct ?? 0,
  min_target: saved?.min_target ?? (saved?.target_sizes?.length ? Math.min(...saved.target_sizes) : 0),
  from_time: saved?.from_time ?? (mcx ? "09:05" : "09:20"), to_time: saved?.to_time ?? (mcx ? "23:15" : "15:15") });

/** When the events of the "Not used" list count after all, or null. */
export function unusedCount(r: AlgoRules): string | null {
  const when = [r.use_new && `in the first ${r.new_minutes} min`, r.use_old && `after ${r.old_minutes} min`].filter(Boolean);
  return when.length ? `Count only ${when.join(" and ")}` : null;
}
/** What stops a test from making sense, or null. */
export function problem(rules: AlgoRules, plan: AlgoPlan): string | null {
  if (plan.from_time >= plan.to_time) return "The start time must be before the end time.";
  if (plan.target_points && plan.target_points < plan.min_target)
    return `No trade is possible: your own target is ${plan.target_points} points, but you trade only ${plan.min_target} or more.`;
  const has = (use: "bullish" | "bearish", side: string) => rules[use].some((id) => id.startsWith(side));
  const can = (use: "bullish" | "bearish", own: string, other: string) => has(use, own) && (rules.check !== "both" || has(use, other));
  if (rules.use_new || rules.use_old) return null;   // a not used event may still count while it is new or once it is old
  if (!can("bullish", "S", "R") && !can("bearish", "R", "S"))
    return rules.check === "both" ? "No trade is possible: a list needs at least one support and one resistance event." : "No trade is possible: add a bullish support event or a bearish resistance event.";
  return null;
}
