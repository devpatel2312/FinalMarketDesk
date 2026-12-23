import { expect, it } from "vitest";
import { DEFAULT_RULES, planOf, startRules } from "./algo";
import { LOGICS, onLogics, setupName } from "./logics";

const plan = planOf(undefined, false);
it("lists every logic once, and the defaults that are on", () => {
  expect(new Set(LOGICS.map((l) => l.id)).size).toBe(LOGICS.length);
  expect(onLogics(DEFAULT_RULES, plan).map((l) => l.id)).toEqual(["lines", "events", "against", "never_today", "use_trend", "use_chain", "exit_on_event"]);
  expect(onLogics(startRules("NIFTY"), plan).map((l) => l.id)).toContain("use_game");
});
it("switches a logic on and off with its tested values", () => {
  const apply = (id: string, on: boolean, r = DEFAULT_RULES, p = plan) => { const c = LOGICS.find((l) => l.id === id)!.set!(on); return [{ ...r, ...c.rules }, { ...p, ...c.plan }] as const; };
  for (const l of LOGICS.filter((x) => x.set)) {
    const [r1, p1] = apply(l.id, true), [r0, p0] = apply(l.id, false, r1, p1);
    expect([l.id, l.on(r1, p1), l.on(r0, p0)]).toEqual([l.id, true, false]);
  }
  expect(apply("flip_minutes", true)[0].flip_minutes).toBe(15);
  expect(apply("trail", true)[1]).toMatchObject({ trail_from: 20, trail_gap: 10, safety_pct: 30 });
  expect(apply("morning", true)[1].to_time).toBe("10:15");
  expect(LOGICS.filter((l) => !l.set).map((l) => l.id)).toEqual(["lines", "events"]);
});
it("checks a setup's name", () => {
  expect([setupName("  NIFTY   morning "), setupName(""), setupName("x".repeat(41))]).toEqual(["NIFTY morning", null, null]);
});
