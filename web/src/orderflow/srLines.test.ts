import { describe, expect, it } from "vitest";
import type { SRCurrent, SRSide } from "../lib/sr";
import { expectedPrice, srLines } from "./srLines";

const side = (x: Partial<SRSide>) => ({ strike: 25800, label: "VOL", lean: "STRONG", up_strike: 26000, up_pct: 74.46,
  down_strike: 25700, down_pct: 64.5, ...x }) as SRSide;
const cur = (resistance: SRSide | null, support: SRSide | null) => ({ resistance, support }) as SRCurrent;

describe("srLines", () => {
  it("draws the level and the second-highest strike, which is only called WTT / WTB when the engine says so", () => {
    expect(srLines(cur(side({}), null))).toEqual([
      { price: 25800, tone: "resistance", label: "Resistance 25,800 · VOL 100%" },
      { price: 25800, tone: "top", label: "EXPECTED TOP 25,800" },
      { price: 26000, tone: "second", label: "R 2nd 26,000 · 74.5%" }]);
    expect(srLines(cur(null, side({ strike: 25600, lean: "WTB", down_strike: 25500, down_pct: 81, up_pct: 82 })))[2])
      .toEqual({ price: 25500, tone: "weak", label: "S WTB 25,500 · 81.0%" });
    expect(srLines(cur(side({ lean: "WTT", up_pct: 90 }), null))[2]).toMatchObject({ tone: "weak", label: "R WTT 26,000 · 90.0%" });
  });
  it("calculates the expected top and bottom", () => {
    expect(expectedPrice(25000, 24900, 75)).toBe(24944);                  // WTB: 35 x 1.6 = 56 down
    expect(expectedPrice(25000, 25100, 75)).toBe(25056);                  // WTT: 56 up
    expect(expectedPrice(25000, 25050, 75)).toBe(25028);                  // 50 points: x 0.8
    expect(expectedPrice(500, 495, 75)).toBe(497.2);                      // 5 points: x 0.08
    expect(expectedPrice(25000, 24900, 75, 50)).toBe(24960);
    expect(expectedPrice(25000, 24900, 30)).toBe(25000);
  });
  it("always draws them: moved for WTT / WTB, on the level itself when it is strong", () => {
    const l = srLines(cur(side({ lean: "WTT", up_strike: 25900, up_pct: 80 }), side({ strike: 25600, lean: "WTB", down_strike: 25500, down_pct: 75 })));
    expect(l.filter((x) => x.tone === "top" || x.tone === "bottom")).toEqual([
      { price: 25864, tone: "top", label: "EXPECTED TOP 25,864" }, { price: 25544, tone: "bottom", label: "EXPECTED BOTTOM 25,544" }]);
  });
  it("copes with missing data", () => {
    expect(srLines(null)).toEqual([]);
    expect(srLines(cur(side({ up_strike: null, down_strike: null }), null))).toHaveLength(2);
  });
});
