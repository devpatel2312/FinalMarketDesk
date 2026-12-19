import { expect, it } from "vitest";
import { BookLevels } from "./bookLevels";
import type { LadderRow } from "./types";

const book = (...rows: [price: number, res: number, sup: number][]) => new Map(rows.map(([p, r, s]) => [p, [p, r, s, 0, 0, 0, 0] as LadderRow]));
const prices = (b: BookLevels) => b.lines.map((l) => [l.tone, l.price]);

it("takes the largest resistance above and support below the price, near the market only", () => {
  const b = new BookLevels();
  b.update(book([25700, 900, 100], [25715, 0, 548], [25730, 900, 0], [25780, 400, 700], [25750, 300, 0], [23000, 0, 9999], [28000, 9999, 0]), 25725, 5, 0);
  expect(b.lines).toEqual([
    { price: 25732.5, tone: "bookResistance", name: "Book resistance", value: "25,730", note: "900" },
    { price: 25717.5, tone: "bookSupport", name: "Book support", value: "25,715", note: "548" }]);
});

it("moves only to a level that stays clearly larger, and at once when its level is gone or passed", () => {
  const n = new BookLevels();
  const go = (now: number, big: number, spot = 1000, held = 100) => { n.update(book([1002, held, 0], [1004, big, 0]), spot, 1, now); return n.lines[0]?.price; };
  expect([go(0, 90), go(1000, 115), go(9000, 115)]).toEqual([1002.5, 1002.5, 1002.5]);              // 15% larger: stays
  expect([go(10_000, 130), go(11_000, 110), go(12_000, 130), go(14_900, 130)]).toEqual([1002.5, 1002.5, 1002.5, 1002.5]);
  expect(go(15_000, 130)).toBe(1004.5);                                                             // 20% larger for 3 s
  expect(go(15_100, 130, 1005)).toBeUndefined();                                                    // the price went through both
  expect(go(15_200, 50)).toBe(1002.5);
  expect(go(15_300, 50, 1000, 0)).toBe(1004.5);                                                     // pulled
  expect(prices(n)).toHaveLength(1);
  n.update(new Map(), 1000, 1, 16_000);
  expect(n.lines).toEqual([]);
});
