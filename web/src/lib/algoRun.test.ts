import { expect, it } from "vitest";
import { type AlgoRun, mergeRun } from "./algoRun";

const run = (v: number, days: object[], more: object = {}) => ({ id: "a", v, symbol: "NIFTY", name: "", state: "running", total: {}, days, ...more }) as unknown as AlgoRun;

it("puts the news into the run and keeps the days that did not change", () => {
  const old = run(5, [{ date: "1", state: "done", trades: [1, 2] }, { date: "2", state: "testing", trades: [3], open: { points: 4 } }]);
  const now = mergeRun(old, run(7, [{ date: "2", state: "testing", open: { points: 9 } }], { total: { points: 1 } }));
  expect(now.days[0]).toBe(old.days[0]);
  expect(now.days[1]).toEqual({ date: "2", state: "testing", trades: [3], open: { points: 9 } });         // a light update keeps the trades
  expect([now.v, now.total]).toEqual([7, { points: 1 }]);
  expect(mergeRun(now, run(8, [{ date: "2", open: null }])).days[1].open).toBeNull();
});
it("ignores an overtaken answer and starts again for another run", () => {
  const now = run(9, [{ date: "1" }]);
  expect(mergeRun(now, run(7, []))).toBe(now);
  expect(mergeRun(now, run(1, [{ date: "3" }], { id: "b" })).days).toEqual([{ date: "3" }]);
});
