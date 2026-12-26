// Every logic that places, stops or closes a trade of the algo (app/algos/expiry_lines.py), as one list with on / off switches
// for the "Trade logics" panel (components/TradeLogics.tsx). Switching one on uses its tested or usual values; the detailed
// settings stay in their own panels.
import type { AlgoPlan, AlgoRules } from "./algo";

type Change = { rules?: Partial<AlgoRules>; plan?: Partial<AlgoPlan> };
export interface Logic {
  id: string; group: "Entry" | "Filter" | "Waiting" | "Exit";
  name: string; what: string;
  /** where its own settings are */
  where: string;
  on: (r: AlgoRules, p: AlgoPlan) => boolean;
  /** what switching it on / off changes; null = it cannot be switched off */
  set: ((on: boolean) => Change) | null;
}
const RUNS = ["S_BOTTOM_STRONG", "S_BOTTOM_WTT", "R_TOP_STRONG", "R_TOP_WTB"];
const minutes = (id: keyof AlgoRules & ("own_there" | "own_arrived" | "shift_wait" | "flip_minutes" | "stable_minutes_lv" | "confirm"), name: string, what: string, value: number): Logic => ({
  id, group: "Waiting", name, what, where: "More rules → Waiting and confirmation",
  on: (r) => (r[id] as number) > 0, set: (on) => ({ rules: { [id]: on ? value : 0 } }) });

export const LOGICS: Logic[] = [
  { id: "lines", group: "Entry", name: "Lines", what: "Trades start where the price touches a chosen line (last expiry lines, support / resistance ...)", where: "Support and resistance lines",
    on: (r) => r.lines.length > 0, set: null },
  { id: "events", group: "Entry", name: "Events", what: "Bullish events allow buys, bearish events sells (both sides, own side, or own side not against a run)", where: "Events to trade",
    on: () => true, set: null },
  { id: "against", group: "Filter", name: "Other side against: friendly / decreasing", what: "When the other side's event is against the trade, it must be friendly, losing control or stable", where: "When the other side is against the trade",
    on: (r) => r.checks.includes("both") && (r.friendly.length > 0 || r.decreasing.length > 0), set: (on) => ({ rules: on ? {} : { friendly: [], decreasing: [] } }) },
  { id: "never_today", group: "Filter", name: "Never today after a run", what: "Bull Run / Blood Bath on the other side ends that direction for the day", where: "When the other side is against the trade",
    on: (r) => r.never_today.length > 0, set: (on) => ({ rules: { never_today: on ? RUNS : [] } }) },
  { id: "use_day", group: "Filter", name: "Whole-day stop", what: "No more trades in a direction once the other side was against it for long today", where: "When the other side is against the trade",
    on: (r) => r.use_day, set: (on) => ({ rules: { use_day: on } }) },
  { id: "use_trend", group: "Filter", name: "WTT / WTB moving the other way", what: "No buy while a WTB % rises, no sell while a WTT % rises", where: "More rules",
    on: (r) => r.use_trend, set: (on) => ({ rules: { use_trend: on } }) },
  { id: "use_game", group: "Filter", name: "Game of percentage", what: "No buy while a strike below a level gains %, no sell while one above gains; stops after shifts", where: "More rules",
    on: (r) => r.use_game, set: (on) => ({ rules: { use_game: on } }) },
  { id: "use_chain", group: "Filter", name: "Option chain strikes", what: "Buy only below the resistance limit, sell only above the support limit", where: "More rules",
    on: (r) => r.use_chain, set: (on) => ({ rules: { use_chain: on } }) },
  { id: "oi_shift", group: "Filter", name: "OI shift", what: "Trade only in the direction the CE / PE OI is moving", where: "More rules",
    on: (r) => r.oi_shift !== "off", set: (on) => ({ rules: { oi_shift: on ? "oi" : "off" } }) },
  { id: "morning", group: "Filter", name: "Morning only", what: "No new trades after 10:15 (the best hours in the 6-month test)", where: "Trading time",
    on: (_r, p) => p.to_time <= "10:15", set: (on) => ({ plan: { to_time: on ? "10:15" : "15:15" } }) },
  minutes("own_there", "Own side's line must be there", "A last expiry line is traded only if its side's line stayed near it (5 min)", 5),
  minutes("own_arrived", "Not when it just arrived", "No trade where the own side's line has only just come to the line (5 min)", 5),
  minutes("shift_wait", "Wait after own level moved", "No buy for a while after support moved down (5 min)", 5),
  minutes("flip_minutes", "Opposite trade after a shift", "A sell allowed for a while after support moved down (15 min; best in the test)", 15),
  minutes("stable_minutes_lv", "Levels unchanged", "Trade only while support and resistance kept their strikes (5 min)", 5),
  minutes("confirm", "Confirm the touch", "Enter a while after the touch, if still near the line (2 min)", 2),
  { id: "shrink", group: "Waiting", name: "WTB / WTT move got smaller", what: "No sell while a WTB strike came nearer to its level, until its % rises", where: "More rules → Waiting and confirmation",
    on: (r) => r.shrink !== "off", set: (on) => ({ rules: { shrink: on ? "wait" : "off" } }) },
  { id: "box_target", group: "Exit", name: "Target: delta box line", what: "The nearest custom-delta 50% box line in the trade's direction is the target (TrueData Algo only; best with the trailing stop)", where: "More rules",
    on: (r) => r.box_target, set: (on) => ({ rules: { box_target: on } }) },
  { id: "exit_on_event", group: "Exit", name: "Close when the event turns", what: "A buy closes when support turns bearish, a sell when resistance turns bullish", where: "More rules",
    on: (r) => r.exit_on_event, set: (on) => ({ rules: { exit_on_event: on } }) },
  { id: "trail", group: "Exit", name: "Trailing stop on the option", what: "From +20 %, then 10 % below the best; safety stop −30 % (best in the test)", where: "Target and stop loss",
    on: (_r, p) => p.trail_from > 0, set: (on) => ({ plan: on ? { trail_from: 20, trail_gap: 10, safety_pct: 30 } : { trail_from: 0, safety_pct: 0 } }) },
  { id: "stop", group: "Exit", name: "Fixed stop loss", what: "A stop loss in points or as a part of the target", where: "Target and stop loss",
    on: (_r, p) => p.stop_points > 0 || p.stop_pct > 0, set: (on) => ({ plan: on ? { stop_pct: 50 } : { stop_points: 0, stop_pct: 0 } }) },
];

/** How many logics are on, and their names. */
export function onLogics(r: AlgoRules, p: AlgoPlan): Logic[] { return LOGICS.filter((l) => l.on(r, p)); }

/** A setup's name: trimmed, 1-40 characters; null when not usable. */
export function setupName(s: string): string | null {
  const t = s.trim().replace(/\s+/g, " ");
  return t.length >= 1 && t.length <= 40 ? t : null;
}
