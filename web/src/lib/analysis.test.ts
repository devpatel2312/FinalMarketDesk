import { expect, it } from "vitest";
import { entries, filtered, groups, istMinutes, ALL, ruleVerdict } from "./analysis";
import type { AlgoDay } from "./algoRun";

const T = (h: number, m: number) => Date.UTC(2026, 11, 11, h - 5, m - 30);          // IST clock time on 11 Dec 2026
const ev = { state: "STRONG", origin: null } as const;
const trade = (h: number, action: "BUY" | "SELL", points: number, money?: number) => ({ action, line: 25000, kind: "expiry", support: ev, resistance: ev,
  entry_time: T(h, 20), entry: 25000, target: 25060, stop: null, exit_time: T(h, 30), exit: 25000 + points, result: "TARGET", points, best: Math.max(points, 0), worst: Math.min(points, 0), pct: 0,
  option: money === undefined ? null : { id: 1, strike: 25000, type: "CE", paid: 100, sold: 100, pct: 0, money } });
const note = (h: number, reason: string, would: "TARGET" | "DAY END", points: number) => ({ action: "BUY", line: 24990, kind: "expiry", support: ev, resistance: ev, time: T(h, 40),
  reason, entry: 24990, would_target: 25050, best: 10, worst: -5, would, would_points: points });
const day = { date: "2026-12-11", state: "done", trades: [trade(9, "BUY", 60, 900), trade(11, "SELL", -20), trade(13, "BUY", 30, 300)],
  notes: [note(10, "EVENTS", "TARGET", 60), note(12, "EVENTS", "DAY END", -40), { ...note(14, "JUMPED", "TARGET", 1), would: null }] } as unknown as AlgoDay;

it("reads the time of day in India", () => { expect(istMinutes(T(9, 20))).toBe(9 * 60 + 20); });
it("lists trades and the touches followed to their end", () => {
  const all = entries([day, { date: "2026-12-12", state: "error" } as AlgoDay]);
  expect(all.map((e) => [e.kind, e.points])).toEqual([["traded", 60], ["skipped", 60], ["traded", -20], ["skipped", -40], ["traded", 30]]);
});
it("filters by direction, kind and time", () => {
  const all = entries([day]);
  expect(filtered(all, ALL).length).toBe(3);
  expect(filtered(all, { ...ALL, action: "BUY" }).map((e) => e.points)).toEqual([60, 30]);
  expect(filtered(all, { ...ALL, kind: "both", from: "10:00", to: "12:30" }).map((e) => e.points)).toEqual([60, -20]);
});
it("groups with totals, the best first", () => {
  const g = groups(filtered(entries([day]), ALL), "hour", true);
  expect(g.map((x) => [x.action, x.key, x.points, x.money])).toEqual([["BUY", "09:00–10:00", 60, 900], ["BUY", "13:00–14:00", 30, 300], ["SELL", "11:00–12:00", -20, null]]);
  const both = groups(filtered(entries([day]), ALL), "result", false)[0];
  expect([both.action, both.count, both.winPct, both.points, both.verdict]).toEqual(["both", 3, 67, 70, "too few"]);
});
it("says what a rule does", () => {
  const r = groups(filtered(entries([day]), { ...ALL, kind: "skipped" }), "reason", false)[0];
  expect([r.key, r.count, r.points, ruleVerdict(r)]).toEqual(["EVENTS", 2, 20, "too few touches"]);
  expect(ruleVerdict({ ...r, count: 9 })).toContain("stops winners");
  expect(ruleVerdict({ ...r, count: 9, points: -5 })).toContain("keep this rule");
});
