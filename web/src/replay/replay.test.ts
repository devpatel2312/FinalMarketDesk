import { describe, expect, it } from "vitest";
import { marketOpen, skipTo, STEPS } from "./replay";

describe("skipTo", () => {
  const c = { t: 100_000, next_tick: 103_000, prev_tick: 99_000 };
  it("offers next tick and 1, 3, 5, 6, 9 minutes", () => expect(STEPS.map((s) => s.value)).toEqual([0, 1, 3, 5, 6, 9]));
  it("moves by minutes inside the session", () => {
    expect(skipTo(100_000, 3, 1, c, 0, 1e9)).toBe(280_000);
    expect(skipTo(100_000, 9, -1, c, 0, 1e9)).toBe(0);
    expect(skipTo(100_000, 5, 1, c, 0, 200_000)).toBe(200_000);
  });
  it("moves to the neighbouring tick, and waits while the clock of this second is unknown", () => {
    expect([skipTo(100_000, 0, 1, c, 0, 1e9), skipTo(100_000, 0, -1, c, 0, 1e9)]).toEqual([103_000, 99_000]);
    expect(skipTo(101_000, 0, 1, c, 0, 1e9)).toBe(101_000);
    expect(skipTo(100_000, 0, 1, null, 0, 1e9)).toBe(100_000);
  });
});

it("knows the Indian market hours", () => {
  const at = (iso: string) => marketOpen(new Date(iso));
  expect([at("2026-12-23T03:44:00Z"), at("2026-12-23T03:46:00Z"), at("2026-12-23T09:59:00Z"), at("2026-12-23T10:00:00Z"), at("2026-12-26T05:00:00Z")])
    .toEqual([false, true, true, false, false]);          // 09:14, 09:16, 15:29, 15:30 IST on a Wednesday; a Saturday
});
