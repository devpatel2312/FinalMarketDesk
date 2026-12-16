import { describe, expect, it } from "vitest";
import type { SRCurrent, SRSide } from "../lib/sr";
import { srLines } from "./srLines";

const side = (x: Partial<SRSide>) => ({ strike: 25800, label: "VOL", lean: "STRONG", up_strike: 26000, up_pct: 74.46,
  down_strike: 25700, down_pct: 64.5, ...x }) as SRSide;
const cur = (resistance: SRSide | null, support: SRSide | null) => ({ resistance, support }) as SRCurrent;

describe("srLines", () => {
  it("draws the level and the second-highest strike, which is only called WTT / WTB when the engine says so", () => {
    expect(srLines(cur(side({}), null))).toEqual([
      { price: 25800, tone: "resistance", label: "Resistance 25,800 · VOL 100%" },
      { price: 26000, tone: "second", label: "R 2nd 26,000 · 74.5%" }]);
    expect(srLines(cur(null, side({ strike: 25600, lean: "WTB", down_strike: 25500, down_pct: 81, up_pct: 82 })))[1])
      .toEqual({ price: 25500, tone: "weak", label: "S WTB 25,500 · 81.0%" });
    expect(srLines(cur(side({ lean: "WTT", up_pct: 90 }), null))[1]).toMatchObject({ tone: "weak", label: "R WTT 26,000 · 90.0%" });
  });
  it("copes with missing data", () => {
    expect(srLines(null)).toEqual([]);
    expect(srLines(cur(side({ up_strike: null, down_strike: null }), null))).toHaveLength(1);
  });
});
