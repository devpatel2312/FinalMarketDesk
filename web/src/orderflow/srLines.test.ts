import { describe, expect, it } from "vitest";
import type { SRCurrent, SRSide } from "../lib/sr";
import { placeLabels } from "./primitives";
import { DEFAULT_LINES, deltaBoxes, expectedPrice, expiryLines, shownOnly, srLines } from "./srLines";

const side = (x: Partial<SRSide>) => ({ strike: 25800, label: "VOL", lean: "STRONG", up_strike: 26000, up_pct: 74.46,
  down_strike: 25700, down_pct: 64.5, ...x }) as SRSide;
const cur = (resistance: SRSide | null, support: SRSide | null) => ({ resistance, support }) as SRCurrent;
const text = (l: ReturnType<typeof srLines>) => l.map((x) => [x.name, x.value, x.note].filter(Boolean).join(" "));

describe("srLines", () => {
  it("draws the level and the closest strike, which is only called WTT / WTB when the engine says so", () => {
    expect(srLines(cur(side({}), null))).toEqual([
      { price: 25800, tone: "resistance", name: "Resistance Strong", value: "25,800" },
      { price: 26000, tone: "second", name: "R 2nd", value: "26,000", note: "74%" }]);
    expect(text(srLines(cur(null, side({ strike: 25600, lean: "WTB", down_strike: 25500, down_pct: 81, up_pct: 82 })))))
      .toEqual(["Support WTB 25,600", "Expected bottom 25,534.4", "S WTB 25,500 81%"]);
    expect(srLines(cur(side({ lean: "WTT", up_pct: 90 }), null))[2]).toMatchObject({ tone: "weak", name: "R WTT", note: "90%" });
  });
  it("calculates the expected top and bottom", () => {
    expect(expectedPrice(25000, 24900, 75)).toBe(24944);                  // WTB: 35 x 1.6 = 56 down
    expect(expectedPrice(25000, 25100, 75)).toBe(25056);                  // WTT: 56 up
    expect(expectedPrice(25000, 25050, 75)).toBe(25028);                  // 50 points: x 0.8
    expect(expectedPrice(500, 495, 75)).toBe(497.2);                      // 5 points: x 0.08
    expect(expectedPrice(25000, 24900, 75, 50)).toBe(24960);
    expect(expectedPrice(25000, 24900, 30)).toBe(25000);
  });
  it("draws them only where they differ from the level", () => {
    const l = srLines(cur(side({ lean: "WTT", up_strike: 25900, up_pct: 80 }), side({ strike: 25600, lean: "WTB", down_strike: 25500, down_pct: 75 })));
    expect(l.filter((x) => x.tone === "top" || x.tone === "bottom").map((x) => x.price)).toEqual([25864, 25544]);
    expect(srLines(cur(side({}), side({}))).some((x) => x.tone === "top" || x.tone === "bottom")).toBe(false);
  });
  it("copes with missing data", () => {
    expect(srLines(null)).toEqual([]);
    expect(srLines(cur(side({ up_strike: null, down_strike: null }), null))).toHaveLength(1);
  });
  it("ignores a fading previous strike, as the level card does", () => {
    const ev = (state: string, challenger: number, pct: number, rises: number[]) => ({ state, origin: "BOTTOM", prev: 25700, challenger, pct, metric: "oi", moving: false, rises });
    const s = side({ lean: "WTB", down_pct: 96, events: [ev("STRONG", 26000, 60, [6, 7]), ev("WTB", 25700, 96, [4, 5])] as SRSide["events"] });
    expect(text(srLines(cur(s, null), 40, 7))).toEqual(["Resistance Strong 25,800 Shifted from Bottom", "R 2nd 26,000 60%"]);
    expect(srLines(cur(s, null), 40, 5)[2]).toMatchObject({ price: 25700, tone: "weak", name: "R WTB", note: "96%" });
  });
});

describe("placeLabels", () => {
  it("keeps the order, never overlaps and stays inside", () => {
    expect(placeLabels([100, 105, 200], 24, 10, 300)).toEqual([100, 124, 200]);
    expect(placeLabels([-50, -20, 290, 400], 24, 10, 300)).toEqual([10, 34, 276, 300]);
    expect(placeLabels([50, 50, 50, 50], 24, 10, 80)).toEqual([10, 33.333333333333336, 56.66666666666667, 80].map((x) => expect.closeTo(x, 5)));
  });
});

describe("lines on and off", () => {
  it("keeps only the chosen kinds", () => {
    const all = srLines(cur(side({ lean: "WTT", up_pct: 90 }), side({ strike: 25600 })));
    const names = (x: object) => shownOnly(all, { ...DEFAULT_LINES, ...x }).map((l) => l.name);
    expect(names({})).toEqual(["Resistance", "Expected top", "R WTT", "Support", "S 2nd"]);
    expect(names({ expected: false, second: false })).toEqual(["Resistance", "R WTT", "Support"]);
    expect(names({ levels: false, weak: false, expected: false })).toEqual(["S 2nd"]);
  });
  it("draws 9 lines above and 9 below the last expiry's close, highest first", () => {
    const l = expiryLines(25710.55);
    expect(l.map((x) => Math.round(x.price - 25710.55))).toEqual([1860, 1410, 1050, 750, 480, 300, 180, 90, 30, -30, -90, -180, -300, -480, -750, -1050, -1410, -1860]);
    expect([l[8].label, l[9].label]).toEqual(["+30  25,740.55", "\u221230  25,680.55"]);
    expect(expiryLines(null)).toEqual([]);
    expect(expiryLines(300).every((x) => x.price > 0)).toBe(true);
  });
});

it("makes the custom delta boxes: now, the last close, and each past day over that day", () => {
  const b = { lo: 24950, hi: 25050, ce: 25050, pe: 24950 };
  const got = deltaBoxes({ state: "done", today: b, yesterday: { date: "2026-12-22", ...b, lo: 24900, pe: 24900 } },
    { days: [{ date: "2026-12-21", ...b, hi: 25000, ce: 25000 }, { date: "2026-12-22", ...b, lo: 24900, pe: 24900 }, { date: "2026-12-23", ...b }] }, "2026-12-23");
  expect(got.map((x) => [x.day, x.lo, x.hi, x.label, new Date(x.from).toISOString(), x.to && new Date(x.to).toISOString()])).toEqual([
    ["past", 24950, 25000, "\u0394 box 21 Dec close", "2026-12-21T03:45:00.000Z", "2026-12-21T10:00:00.000Z"],
    ["past", 24900, 25050, "\u0394 box 22 Dec close", "2026-12-22T03:45:00.000Z", "2026-12-22T10:00:00.000Z"],
    ["close", 24900, 25050, "\u0394 box last close (22 Dec)", "2026-12-23T03:45:00.000Z", null],
    ["now", 24950, 25050, "\u0394 box now", "2026-12-23T03:45:00.000Z", null]]);
  expect(deltaBoxes({ state: "running" }, { days: [{ date: "2026-12-22", ...b }] }, "2026-12-23").map((x) => x.day)).toEqual(["past", "close"]);   // last close from the days
  expect(DEFAULT_LINES.delta).toBe(false);
});
