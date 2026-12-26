import { expect, it } from "vitest";
import { againstEvents, ALGO_EVENTS, canBeFriendly, lineText, losingControl, toggled, DEFAULT_EVENTS, DEFAULT_RULES, eventsText, moveEvent, planOf, CANCELLED, orderGroup, problem, rulesFor, signalRows, startRules, withStarts, type AlgoTrade, unusedCount, useOf } from "./algo";

it("names the events of a trade", () => {
  expect(eventsText({ support: { state: "WTT", origin: null }, resistance: { state: "STRONG", origin: "TOP" } }))
    .toBe("WTT Sup (Bullish) / Res (Strong) Shifted from Top (Blood Bath)");
});
it("starts with every event in the list of its signal", () => {
  expect([ALGO_EVENTS.length, new Set(ALGO_EVENTS.map((e) => e.id)).size, DEFAULT_EVENTS.bullish.length, DEFAULT_EVENTS.bearish.length]).toEqual([22, 22, 11, 11]);
  expect(["S_STRONG", "R_STRONG", "S_BOTTOM_WTB", "R_TOP_WTT", "S_TOP_SHIFT"].map((id) => useOf(DEFAULT_EVENTS, id))).toEqual(["bullish", "bearish", "bearish", "bullish", "bearish"]);
});
it("moves an event between the lists, never into two", () => {
  let l = moveEvent(DEFAULT_EVENTS, "S_WTT", "bearish");
  expect([useOf(l, "S_WTT"), l.bullish.length, l.bearish.length]).toEqual(["bearish", 10, 12]);
  l = moveEvent(moveEvent(l, "S_WTT", "bearish"), "S_WTT", "unused");
  expect([useOf(l, "S_WTT"), l.bullish.length, l.bearish.length]).toEqual(["unused", 10, 11]);
  expect(moveEvent(l, "something dropped from elsewhere", "bullish")).toEqual(l);
});
it("keeps the plan per instrument, with the market's hours", () => {
  expect(planOf(undefined, false)).toEqual({ target_points: 0, stop_points: 0, min_target: 0, option_min: 5, option_max: 0, trail_from: 0, trail_gap: 10, safety_pct: 0, stop_pct: 0, exit_on: "option", from_time: "09:20", to_time: "15:15" });
  expect(planOf({ target_points: 60, stop_points: 30 }, true)).toEqual({ target_points: 60, stop_points: 30, min_target: 0, option_min: 5, option_max: 0, trail_from: 0, trail_gap: 10, safety_pct: 0, stop_pct: 0, exit_on: "option", from_time: "09:05", to_time: "23:15" });
});
it("keeps the rules per instrument", () => {
  const shared = { exit_on_event: false }, own = { NIFTY: { never_today: [] } };
  expect([rulesFor(own, shared, "NIFTY"), rulesFor(own, shared, "SENSEX"), rulesFor({}, {}, "GOLD")]).toEqual([{ ...DEFAULT_RULES, never_today: [] }, { ...DEFAULT_RULES, ...shared }, DEFAULT_RULES]);
});
it("puts in the starting setups of the three indices", () => {
  const x = withStarts({ algoRulesOf: { NIFTY: { use_day: true }, GOLD: { across: 2 } }, algoPoints: { NIFTY: { stop_points: 30, target_points: 60, from_time: "10:00", option_min: 9 } } });
  const start = { ...DEFAULT_RULES, exit_on_event: true };
  expect([x.algoRulesOf.NIFTY, x.algoRulesOf.SENSEX, x.algoRulesOf.BANKNIFTY, x.algoRulesOf.GOLD]).toEqual([{ ...start, never_today: [], use_game: true, game_stop: "strong" }, start, { ...start, never_today: [] }, { across: 2 }]);
  expect(planOf(x.algoPoints.NIFTY, false)).toEqual({ target_points: 0, stop_points: 0, stop_pct: 0, min_target: 0, option_min: 9, option_max: 0, trail_from: 0, trail_gap: 10, safety_pct: 0, exit_on: "option", from_time: "10:00", to_time: "15:15" });
  expect([startRules("SENSEX"), startRules("GOLD")]).toEqual([start, DEFAULT_RULES]);
});
it("closes at the target or when the event turns, for every instrument", () => {
  expect(["NIFTY", "SENSEX", "GOLD"].map((s) => [startRules(s).exit_on_event, startRules(s).turn_wait])).toEqual([[true, 0], [true, 0], [true, 0]]);
  expect([planOf(undefined, false).stop_points, planOf(undefined, true).stop_pct]).toEqual([0, 0]);
});
it("trades the last expiry lines at first and names the others", () => {
  expect([startRules("NIFTY").lines, startRules("GOLD").lines]).toEqual([["expiry"], ["expiry"]]);
  expect(problem({ ...DEFAULT_RULES, lines: [] }, planOf(undefined, false))).toContain("at least one line");
  const t = { support: { state: "WTB", origin: null }, resistance: { state: "WTT", origin: null } } as const;
  expect(([["BUY", undefined], ["BUY", "weak"], ["SELL", "weak"], ["SELL", "expected"], ["BUY", "average"], ["SELL", "level"]] as const).map(([action, kind]) => lineText({ ...t, action, kind })))
    .toEqual(["Support line", "Support WTB line", "Resistance WTT line", "Expected top", "Support average", "Resistance strike"]);
});
it("uses the game of percentage for NIFTY only", () => {
  expect(["NIFTY", "SENSEX", "BANKNIFTY", "GOLD"].map((s) => [startRules(s).use_game, startRules(s).game_stop])).toEqual([[true, "strong"], [false, "strong"], [false, "strong"], [false, "strong"]]);
});
it("checks the option chain strikes at first", () => { expect(["NIFTY", "SENSEX", "GOLD"].map((s) => startRules(s).use_chain)).toEqual([true, true, true]); });
it("keeps the smallest of the target sizes ticked earlier", () => {
  expect([[60, 90], [30], []].map((target_sizes) => planOf({ target_sizes }, false).min_target)).toEqual([60, 30, 0]);
  expect(planOf({ target_sizes: [60], min_target: 0 }, false).min_target).toBe(0);
});
it("says when a not used event counts", () => {
  const at = (x: object) => unusedCount({ ...DEFAULT_RULES, ...x });
  expect([at({}), at({ use_new: true }), at({ use_old: true }), at({ use_new: true, use_old: true, old_minutes: 45 })])
    .toEqual([null, "Count only in the first 5 min", "Count only after 30 min", "Count only in the first 5 min and after 45 min"]);
});
it("checks the ticked checks", () => {
  const plan = planOf(undefined, false), none = { ...DEFAULT_RULES, bullish: [], bearish: [] };
  expect([problem({ ...DEFAULT_RULES, checks: [] }, plan), problem({ ...none, checks: ["delta"] }, plan), problem({ ...none, checks: ["delta", "both"] }, plan)])
    .toEqual(["Choose at least one check.", null, expect.stringContaining("No trade is possible")]);
});
it("says when no trade is possible", () => {
  const plan = planOf(undefined, false), only = (bullish: string[], bearish: string[] = []) => ({ ...DEFAULT_RULES, bullish, bearish });
  expect(problem(DEFAULT_RULES, plan)).toBeNull();
  expect(problem(DEFAULT_RULES, { ...plan, to_time: "09:00" })).toContain("before");
  expect(problem(DEFAULT_RULES, { ...plan, option_min: 100, option_max: 50 })).toContain("highest option price");
  expect(problem(DEFAULT_RULES, { ...plan, target_points: 45, min_target: 50 })).toContain("only 50 or more");
  expect([problem(DEFAULT_RULES, { ...plan, min_target: 90 }), problem(DEFAULT_RULES, { ...plan, target_points: 50, min_target: 50 })]).toEqual([null, null]);
  expect(problem(only(["S_WTT"]), plan)).toContain("one support and one resistance");
  expect([problem(only(["S_WTT", "R_WTT"]), plan), problem({ ...only(["S_WTT"]), checks: ["side"] }, plan), problem({ ...only(["S_WTT"]), checks: ["guard"] }, plan)]).toEqual([null, null, null]);
  expect([problem({ ...only([]), use_new: true }, plan), problem({ ...only([]), use_old: true }, plan)]).toEqual([null, null]);
});
it("offers the events that speak against the trade", () => {
  const ids = (r: object, side: "S" | "R") => againstEvents({ ...DEFAULT_RULES, ...r }, side).map((e) => e.id);
  expect(ids({}, "S").sort()).toEqual(["S_BOTTOM_SHIFT", "S_BOTTOM_STRONG", "S_BOTTOM_WTT", "S_STRONG", "S_TOP_WTT", "S_WTT"]);
  expect(ids({}, "R").sort()).toEqual(["R_BOTTOM_WTB", "R_STRONG", "R_TOP_SHIFT", "R_TOP_STRONG", "R_TOP_WTB", "R_WTB"]);
  const moved = moveEvent(DEFAULT_EVENTS, "S_WTT", "unused");
  expect([ids(moved, "S").includes("S_WTT"), ids({ ...moved, never_today: ["S_WTT"] }, "S").includes("S_WTT")]).toEqual([false, true]);       // a ticked one can still be unticked
  expect(DEFAULT_RULES.friendly.every((id) => canBeFriendly(ALGO_EVENTS.find((e) => e.id === id)!))).toBe(true);
  const runs = ["S_BOTTOM_STRONG", "S_BOTTOM_WTT", "R_TOP_STRONG", "R_TOP_WTB"];
  expect([...DEFAULT_RULES.decreasing, ...runs].sort()).toEqual([...ids({}, "S"), ...ids({}, "R")].sort());                    // all but Bull Run and Blood Bath
  expect([toggled(["S_WTT"], "S_WTT"), toggled([], "S_WTT")]).toEqual([[], ["S_WTT"]]);
  expect(losingControl({ id: "S_WTT", side: "S", state: "WTT", origin: null })).toBe("its WTT % is decreasing");
});
it("says what became of an order", () => {
  expect((["WAITING", "OPEN", "SOLD", "CANCELLED"] as const).map((status) => orderGroup({ status }))).toEqual(["waiting", "executed", "executed", "cancelled"]);
  expect(["PRICE CHANGED", "SUPPORT STILL BULLISH", "OI UP"].map(CANCELLED)).toEqual(["the option's price changed", "the events changed", "the OI shift changed"]);
});
it("judges a signal only after enough trades", () => {
  const ev = (state: string) => ({ state, origin: null }), t = (action: string, points: number, res: string) => ({ action, points, pct: points / 100, support: ev("STRONG"), resistance: ev(res), option: { money: points * 2 } }) as unknown as AlgoTrade;
  const rows = signalRows([...[10, 10, 10, -5, -5].map((p) => t("BUY", p, "WTT")), ...[5, -5, -5, -5, -5].map((p) => t("SELL", p, "WTB")), t("BUY", 99, "WTB")]);
  expect(rows.map((r) => [r.action, r.trades, r.wins, r.points, r.money, r.verdict])).toEqual([["BUY", 1, 1, 99, 198, "too few"], ["BUY", 5, 3, 20, 40, "friendly"], ["SELL", 5, 1, -15, -30, "not friendly"]]);
});
