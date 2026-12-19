import { expect, it } from "vitest";
import { clockText, timeLeft } from "./candleTimer";

const M = 60_000, t = 1_797_000_000_000 - (1_797_000_000_000 % (5 * M));

it("counts down to the end of the candle", () => {
  expect([timeLeft(t, "5m", t, true), timeLeft(t, "5m", t + 28_000, true), timeLeft(t, "1m", t + 59_000, false)]).toEqual([5 * M, 272_000, 1000]);
  expect(timeLeft(t, "1d", t, true)).toBeNull();
});
it("live: the next candle counts before its first trade; historical: the finished last candle stays at zero", () => {
  expect([timeLeft(t, "5m", t + 5 * M, true), timeLeft(t, "5m", t + 5 * M + 2000, true)]).toEqual([5 * M, 298_000]);
  expect([timeLeft(t, "5m", t + 5 * M, false), timeLeft(t, "5m", t + 9 * M, false)]).toEqual([0, 0]);
});
it("is written as minutes and seconds", () => {
  expect([272_000, 271_400, 0, 300_000, 3_725_000].map(clockText)).toEqual(["04:32", "04:32", "00:00", "05:00", "1:02:05"]);
});
