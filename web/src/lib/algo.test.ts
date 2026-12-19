import { expect, it } from "vitest";
import { ALGO_EVENTS, DEFAULT_EVENTS, DEFAULT_RULES, eventsText, moveEvent, planOf, problem, useOf } from "./algo";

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
  expect(planOf(undefined, false)).toEqual({ target_points: 0, stop_points: 0, near_points: 0, from_time: "09:20", to_time: "15:15" });
  expect(planOf({ target_points: 60, stop_points: 30 }, true)).toEqual({ target_points: 60, stop_points: 30, near_points: 0, from_time: "09:05", to_time: "23:15" });
  expect([planOf(undefined, false, "NIFTY").near_points, planOf({ near_points: 0 }, false, "NIFTY").near_points]).toEqual([25, 0]);
});
it("says when no trade is possible", () => {
  const plan = planOf(undefined, false), only = (bullish: string[], bearish: string[] = []) => ({ ...DEFAULT_RULES, bullish, bearish });
  expect(problem(DEFAULT_RULES, plan)).toBeNull();
  expect(problem(DEFAULT_RULES, { ...plan, to_time: "09:00" })).toContain("before");
  expect(problem(only(["S_WTT"]), plan)).toContain("one support and one resistance");
  expect([problem(only(["S_WTT", "R_WTT"]), plan), problem({ ...only(["S_WTT"]), check: "side" }, plan), problem({ ...only(["S_WTT"]), check: "guard" }, plan)]).toEqual([null, null, null]);
  expect(problem({ ...only([]), use_new: true }, plan)).toBeNull();
});
