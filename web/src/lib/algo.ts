// The events + last expiry lines algo (app/algos/expiry_lines.py): its settings, and the trades of a test report.
import type { SREvent } from "./sr";
import { describe } from "./srEvents";

type Ev = Pick<SREvent, "state" | "origin">;
/** The lines that can be traded (LINES in app/algos/expiry_lines.py). */
export const LINE_KINDS = [
  { id: "expiry", name: "Last expiry lines", hint: "18 fixed lines around the last expiry close" },
  { id: "level", name: "Support / Resistance", hint: "The support and resistance strikes of the option chain" },
  { id: "weak", name: "WTT / WTB lines", hint: "The WTT or WTB strike of support and resistance" },
  { id: "expected", name: "Expected top / bottom", hint: "As on the order-flow chart. A strong level is used as it is" },
  { id: "average", name: "Average of the three above", hint: "Of support or resistance, its WTT / WTB and expected line" }] as const;
export type LineKind = (typeof LINE_KINDS)[number]["id"];
/** "Support line" of a trade by the kind of line that was touched. */
export function lineText(t: Pick<AlgoTouch, "action" | "kind"> & Partial<AlgoTouch>): string {
  const buy = t.action === "BUY", ev = buy ? t.support : t.resistance;
  return t.kind === "level" ? (buy ? "Support strike" : "Resistance strike") : t.kind === "weak" ? `${buy ? "Support" : "Resistance"} ${ev?.state ?? "WTT / WTB"} line`
    : t.kind === "expected" ? (buy ? "Expected bottom" : "Expected top") : t.kind === "average" ? (buy ? "Support average" : "Resistance average") : `${buy ? "Support" : "Resistance"} line`;
}
/** A touched line, and the events at that moment. */
export interface AlgoTouch { action: "BUY" | "SELL"; line: number; kind?: LineKind; support: Ev; resistance: Ev }
export interface AlgoTrade extends AlgoTouch {
  entry_time: number; entry: number; target: number | null; stop: number | null;
  /** exit on the option: its target and stop loss (Rs, the option's bid) */
  opt_target?: number | null; opt_stop?: number | null;
  exit_time: number; exit: number; result: "TARGET" | "STOP" | "EVENT" | "TRAIL" | "SMALLER MOVE" | "DAY END" | "OPEN"; points: number; best: number; worst: number;
  /** points as a part of the entry price */
  pct: number;
  /** the option bought for it; null = none could be bought */
  option?: OptionResult | null;
}
/** entry / would_*: the touch followed as if it had been traded (index points, same target, no stop); would null = still running */
export interface AlgoNote extends AlgoTouch { time: number; entry?: number; would_target?: number | null; best?: number; worst?: number;
  would?: "TARGET" | "DAY END" | null; would_points?: number | null; reason: "EVENTS" | "EVENTS NOT ALLOWED" | "RECENT BEARISH RESISTANCE" | "RECENT BULLISH SUPPORT" | "BLOOD BATH" | "BULL RUN" | "NO TARGET" | "SMALL TARGET" | "OI DOWN" | "OI UP" | "OI CHANGE DOWN" | "OI CHANGE UP" | "RESISTANCE WTT RISING" | "RESISTANCE WTB RISING" | "SUPPORT WTT RISING" | "SUPPORT WTB RISING" | "DAY BULLISH" | "DAY BEARISH" | "NEVER TODAY" | "SUPPORT STILL BULLISH" | "RESISTANCE STILL BEARISH" | "JUMPED" | "ABOVE RESISTANCE" | "BELOW SUPPORT" | "GAME PRESSURE DOWN" | "GAME PRESSURE UP" | "GAME NO BUY TODAY" | "GAME NO SELL TODAY" | "NO SUPPORT THERE" | "NO RESISTANCE THERE" | "SUPPORT JUST ARRIVED" | "RESISTANCE JUST ARRIVED" | "SUPPORT JUST SHIFTED DOWN" | "RESISTANCE JUST SHIFTED UP" | "LEVELS NOT STABLE" | "NOT CONFIRMED" | "WTB MOVE SMALLER" | "WTT MOVE SMALLER" | "NO DELTA BOX" | "INSIDE DELTA BOX" | "DELTA BOX BELOW" | "DELTA BOX ABOVE" }

/** Bought at the ask, sold (or worth now) at the bid. money: for one lot. */
export interface OptionResult { id: number; strike: number; type: "CE" | "PE"; paid: number; sold: number; pct: number; money: number }
export interface AlgoOrder { id: number; strike: number; type: "CE" | "PE"; price: number; aim: number; aim_pct: number;
  /** Rs per unit of time value lost by the close; fair price against the ask in % (+ = undervalued) */
  theta?: number; value_pct?: number; line: number; goal: number; placed: number;
  status: "WAITING" | "OPEN" | "SOLD" | "CANCELLED"; reason: string | null; ended: number | null; bought: number | null; paid: number | null; sold: number | null; pct: number | null; money: number | null }
export type OrderGroup = "waiting" | "executed" | "cancelled";
export const orderGroup = (o: Pick<AlgoOrder, "status">): OrderGroup => (o.status === "WAITING" ? "waiting" : o.status === "CANCELLED" ? "cancelled" : "executed");
const WHY: Record<string, string> = { "DAY BULLISH": "no more sells today", "DAY BEARISH": "no more buys today", "GAME NO BUY TODAY": "no more buys today", "GAME NO SELL TODAY": "no more sells today", "NEVER TODAY": "this direction is over for today", "NO LINE": "the price moved on to other lines", "PRICE CHANGED": "the option's price changed", "BETTER OPTION": "another strike is better now", "RECENT BEARISH RESISTANCE": "recent bearish resistance signal", "RECENT BULLISH SUPPORT": "recent bullish support signal",
  "NO OPTION": "no option to buy", "OTHER TRADE": "another trade began", "TIME OVER": "the trading time is over", "DAY END": "the market closed", JUMPED: "the price jumped over the line",
  "SMALL TARGET": "the target is too near", "NO TARGET": "there is no next line", "ABOVE RESISTANCE": "the price is not below the resistance limit", "BELOW SUPPORT": "the price is not above the support limit" };
/** Every other reason says that the events or the OI do not fit any more. */
export const CANCELLED = (reason: string | null) => WHY[reason ?? ""] ?? (reason?.startsWith("OI") ? "the OI shift changed" : reason?.startsWith("GAME") ? "the game of percentage changed" : "the events changed");

export const RESULT = { TARGET: "Target", STOP: "Stop loss", EVENT: "Event turned", TRAIL: "Trailing stop", "SMALLER MOVE": "Move got smaller", "DAY END": "Day end", OPEN: "Open" } as const;
/** "Sup (Strong) Shifted from Bottom (Bull Run) / Strong Res (Slightly Bearish)" */
export function eventsText(x: Pick<AlgoTouch, "support" | "resistance">): string {
  return (["S", "R"] as const).map((side) => { const d = describe({ side, ...(side === "S" ? x.support : x.resistance) }); return `${d.name} (${d.signal})`; }).join(" / ");
}

/** How the trades of each signal ended: one row per direction and pair of events, the best first. */
export interface SignalRow { key: string; action: "BUY" | "SELL"; text: string; trades: number; wins: number; points: number; pct: number; money: number | null; verdict: "friendly" | "not friendly" | "too few" }
export const ENOUGH = 5;                             // trades before a signal is judged
export function signalRows(trades: AlgoTrade[]): SignalRow[] {
  const by = new Map<string, SignalRow>();
  for (const t of trades) {
    const text = eventsText(t), key = `${t.action} ${text}`;
    const r = by.get(key) ?? { key, action: t.action, text, trades: 0, wins: 0, points: 0, pct: 0, money: null, verdict: "too few" as const };
    by.set(key, { ...r, trades: r.trades + 1, wins: r.wins + (t.points > 0 ? 1 : 0), points: r.points + t.points, pct: r.pct + t.pct, money: t.option ? (r.money ?? 0) + t.option.money : r.money });
  }
  return [...by.values()].map((r) => ({ ...r, verdict: r.trades < ENOUGH ? "too few" as const : r.points > 0 ? "friendly" as const : "not friendly" as const })).sort((a, b) => b.points - a.points);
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

// ---------------------------------------------------------------- the other side against the trade
export const toggled = (l: EventId[], id: EventId) => (l.includes(id) ? l.filter((x) => x !== id) : [...l, id]);
/** The events of a side that speak against the trade at the other one: bullish support, bearish resistance. A ticked one stays in view. */
export const againstEvents = (r: AlgoRules, side: "S" | "R") => ALGO_EVENTS.filter((e) => e.side === side && (useOf(r, e.id) === (side === "S" ? "bullish" : "bearish") || r.never_today.includes(e.id)));
/** giving_way() on the server knows no weakness of a level that is trying to move the other way. */
export const canBeFriendly = (e: AlgoEvent) => e.state !== (e.side === "S" ? "WTB" : "WTT");
/** The % that pulls the level against the trade, in words. */
export const pull = (e: AlgoEvent) => (e.state === "WTT" || e.state === "WTB" ? `its ${e.state} %` : e.side === "S" ? "the strongest higher strike's %" : "the strongest lower strike's %");
/** When such an event loses control, in words. */
export const losingControl = (e: AlgoEvent) => (e.state === "WTT" || e.state === "WTB" ? `its ${e.state} % is decreasing`
  : e.side === "S" ? "a lower strike's % is increasing, no higher one's" : "a higher strike's % is increasing, no lower one's");

// ---------------------------------------------------------------- settings
/** Kept per instrument: points and market hours differ. */
export interface AlgoPlan { target_points: number; stop_points: number;
  target_mode: "lines" | "points";
  /** stop loss as a part of the distance to the target, in %; 0 = stop_points */
  stop_pct: number; from_time: string; to_time: string;
  /** traded only when the target is at least so many points away; 0 = every target */
  min_target: number;
  /** only options priced from option_min to option_max are bought, in Rs; option_max 0 = no upper limit */
  option_min: number; option_max: number;
  /** on the option bought: trailing stop from this gain in % (0 = off), then this many % points below its best; safety stop in % (0 = none) */
  trail_from: number; trail_gap: number; safety_pct: number;
  /** target and stop loss in points of the option bought, or of the index */
  exit_on: "option" | "index" }
export const STOPS = [{ pct: 0, label: "Points" }, { pct: 50, label: "Half of the target" }, { pct: 10, label: "10% of the target" }];
export const MIN_TARGETS = [0, 30, 40, 50, 60, 90];
export const CHECKS = [
  { id: "both", name: "Both sides", hint: "Support and resistance events must agree (or the other side gives way)" },
  { id: "side", name: "Single side", hint: "Buy: the support event only; sell: the resistance event only" },
  { id: "guard", name: "Own side, not against a run", hint: "Single side, and never against Bull Run / Blood Bath" },
  { id: "delta", name: "Delta box (last close)", hint: "Last close's custom-delta box below the price: sell; above: buy; price inside it: no trade (TrueData Algo)" }] as const;
export type Check = (typeof CHECKS)[number]["id"];
export interface AlgoRules extends EventLists {
  /** the lines that are support and resistance */
  lines: LineKind[]; target_lines: LineKind[];
  /** both: the own side agrees, and the other one too or it is giving way (giving_way on the server) */
  /** every one ticked must allow the trade; "delta": the last close's custom-delta box (below the price: sell, above: buy) */
  checks: Check[]; exit_on_event: boolean;
  /** block a buy after bearish resistance signals or a sell after bullish support signals, for this many minutes */
  block_recent_opposite: boolean; recent_opposite_minutes: number;
  /** minutes a losing trade waits for its entry price after the event turned; 0 = close at once */
  turn_wait: number; use_new: boolean; new_minutes: number; use_old: boolean; old_minutes: number;
  /** buy only below a limit from the option chain's resistance, sell only above one from its support (limit() on the server) */
  use_chain: boolean;
  /** game of percentage (app/algos/accuracy.py): no buy while a strike below support or resistance is rising, no sell while one above is
   *  rising, after a shift and the whole-day stop */
  use_game: boolean;
  /** when the game of percentage's whole-day stop ends: rest of the day, WTB / WTT % falls, level Strong again, or only from the 3rd time */
  game_stop: "day" | "falls" | "strong" | "third";
  /** waiting and confirmation, minutes, 0 = off (app/algos/expiry_lines.py): a last expiry line is traded only when its side's lines were
   *  near it so long (375 = all day); not when they have just arrived; no trade so long after its level moved against it; the opposite
   *  trade allowed so long after that; only while both strikes stayed the same so long; enter so long after the touch if still near */
  /** a WTB (WTT) whose strike comes nearer to its level: no sell (buy) until its % rises; "exit" also closes the open one */
  shrink: "off" | "wait" | "exit";
  /** target: the nearest custom-delta box line in the trade's direction instead of the next line (TrueData Algo only) */
  box_target: boolean;
  own_there: number; own_arrived: number; shift_wait: number; flip_minutes: number; stable_minutes_lv: number; confirm: number;
  /** no trade while the % of a WTT / WTB strike is higher than so many minutes ago (which ones: RISING on the server) */
  use_trend: boolean; trend_minutes: number;
  /** only the trades that fit where CE and PE OI have moved since so many minutes ago */
  oi_shift: "off" | "oi" | "change" | "both"; shift_minutes: number;
  /** no more sells today once support was bullish for so many minutes in total; no more buys once resistance was bearish */
  use_day: boolean; day_minutes: number;
  /** once one of these was on the other side today, that direction is over for the day */
  never_today: EventId[];
  /** traded against while they lose control, or (use_stable) are stable for trend_minutes */
  friendly: EventId[]; use_stable: boolean;
  /** traded against only while the % that pulls the level against the trade is decreasing, or (or_stable) as high as stable_minutes ago; goes before friendly */
  decreasing: EventId[]; or_stable: boolean; stable_minutes: number;
  /** strikes past the price where the events' support and resistance strikes are looked for; 1 = as in the option chain */
  across: number }
export const DEFAULT_RULES: AlgoRules = { lines: ["expiry"], target_lines: ["expiry"], checks: ["both"], exit_on_event: true, turn_wait: 0, block_recent_opposite: true, recent_opposite_minutes: 30, use_new: false, new_minutes: 5, use_old: false, old_minutes: 30, use_chain: true, use_game: false, game_stop: "strong", own_there: 0, own_arrived: 0, shift_wait: 0, flip_minutes: 0, stable_minutes_lv: 0, confirm: 0, shrink: "off", box_target: false, use_trend: true, trend_minutes: 30, oi_shift: "off", shift_minutes: 30, use_day: false, day_minutes: 30, never_today: ["S_BOTTOM_STRONG", "S_BOTTOM_WTT", "R_TOP_STRONG", "R_TOP_WTB"], friendly: ["S_STRONG", "S_WTT", "S_BOTTOM_SHIFT", "S_BOTTOM_STRONG", "R_STRONG", "R_WTB", "R_TOP_SHIFT", "R_TOP_STRONG"], use_stable: true, decreasing: ["S_STRONG", "S_WTT", "S_BOTTOM_SHIFT", "S_TOP_WTT", "R_STRONG", "R_WTB", "R_TOP_SHIFT", "R_BOTTOM_WTB"], or_stable: true, stable_minutes: 60, across: 1, ...DEFAULT_EVENTS };
/** What the three indices start with: no stop loss, a trade closes at its target or when its event turns. The rest is as in DEFAULT_RULES:
 *  Bull Run and Blood Bath end a direction for the day (not for NIFTY and BANKNIFTY, where that stopped the good trades), against the
 *  other events it trades only while their % is decreasing or stable. */
const START: { rules: Partial<AlgoRules>; plan: Partial<AlgoPlan> } = { rules: { exit_on_event: true, turn_wait: 0 }, plan: { target_points: 0, stop_points: 0, stop_pct: 0, min_target: 0 } };
export const STARTS: Record<string, typeof START> = { NIFTY: { ...START, rules: { ...START.rules, never_today: [], use_game: true, game_stop: "strong" } }, SENSEX: START, BANKNIFTY: { ...START, rules: { ...START.rules, never_today: [] } } };
export const startRules = (symbol: string): AlgoRules => ({ ...DEFAULT_RULES, ...STARTS[symbol]?.rules });
type Saved = { algoRulesOf?: Record<string, Partial<AlgoRules>>; algoPoints?: Record<string, Partial<AlgoPlan>> };
/** Puts these setups in place of what is saved for the three; their times and the cheapest option stay. */
export function withStarts({ algoRulesOf, algoPoints }: Saved): Required<Saved> {
  const all = Object.keys(STARTS);
  return { algoRulesOf: { ...algoRulesOf, ...Object.fromEntries(all.map((s) => [s, startRules(s)])) },
    algoPoints: { ...algoPoints, ...Object.fromEntries(all.map((s) => [s, { ...algoPoints?.[s], ...STARTS[s].plan }])) } };
}
/** The rules of one instrument: its own, or until it has some those that were shared by all instruments. */
export const rulesFor = (own: Record<string, Partial<AlgoRules>>, shared: Partial<AlgoRules>, symbol: string): AlgoRules => ({ ...DEFAULT_RULES, ...(own[symbol] ?? shared) });
/** `target_sizes`: the ticked sizes this setting was before; the smallest one is kept. */
export const planOf = (saved: Partial<AlgoPlan & { target_sizes: number[] }> | undefined, mcx: boolean): AlgoPlan => ({
  target_points: saved?.target_points ?? 0, stop_points: saved?.stop_points ?? 0, stop_pct: saved?.stop_pct ?? 0,
  target_mode: saved?.target_mode ?? (saved?.target_points ? "points" : "lines"),
  min_target: saved?.min_target ?? (saved?.target_sizes?.length ? Math.min(...saved.target_sizes) : 0),
  option_min: saved?.option_min ?? 5, option_max: saved?.option_max ?? 0, trail_from: saved?.trail_from ?? 0, trail_gap: saved?.trail_gap ?? 10, safety_pct: saved?.safety_pct ?? 0, exit_on: saved?.exit_on ?? "option",
  from_time: saved?.from_time ?? (mcx ? "09:05" : "09:20"), to_time: saved?.to_time ?? (mcx ? "23:15" : "15:15") });

/** When the events of the "Not used" list count after all, or null. */
export function unusedCount(r: AlgoRules): string | null {
  const when = [r.use_new && `in the first ${r.new_minutes} min`, r.use_old && `after ${r.old_minutes} min`].filter(Boolean);
  return when.length ? `Count only ${when.join(" and ")}` : null;
}
/** What stops a test from making sense, or null. */
export function problem(rules: AlgoRules, plan: AlgoPlan): string | null {
  if (!rules.lines.length) return "Choose at least one entry line.";
  if (plan.target_mode === "lines" && !rules.target_lines.length) return "Choose at least one target line.";
  if (plan.target_mode === "points" && plan.target_points < 1) return "Set a positive target distance.";
  if (!rules.checks.length) return "Choose at least one check.";
  if (plan.from_time >= plan.to_time) return "The start time must be before the end time.";
  if (plan.option_max && plan.option_max < plan.option_min) return "The highest option price must be above the lowest.";
  const has = (use: "bullish" | "bearish", side: string) => rules[use].some((id) => id.startsWith(side));
  const listed = (side: string) => has("bullish", side) || has("bearish", side);
  if (rules.use_new || rules.use_old || !rules.checks.some((c) => c !== "delta")) return null;   // the delta box alone: the lists do not matter   // a not used event may still count while it is new or once it is old
  if ((!has("bullish", "S") && !has("bearish", "R")) || (rules.checks.includes("both") && (!listed("S") || !listed("R"))))
    return rules.checks.includes("both") ? "No trade is possible: add a bullish support or a bearish resistance event, and at least one support and one resistance event." : "No trade is possible: add a bullish support event or a bearish resistance event.";
  return null;
}
