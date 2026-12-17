import { expect, it } from "vitest";
import { monthGrid, shiftMonth } from "./calendar";

it("lays out a month from Monday", () => {
  const g = monthGrid("2026-12");                          // 1 Dec 2026 is a Tuesday
  expect(g.slice(0, 3)).toEqual([null, "2026-12-01", "2026-12-02"]);
  expect(g).toHaveLength(32);
  expect(monthGrid("2027-02").filter(Boolean)).toHaveLength(28);
});
it("crosses the year", () => expect([shiftMonth("2026-12", 1), shiftMonth("2027-01", -1)]).toEqual(["2027-01", "2026-12"]));
