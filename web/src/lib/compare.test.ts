import { describe, expect, it } from "vitest";
import { align, type Bar, difference, inWindow, mergeBars, mergeLive, normalise, normBar, presetRange, ratio, windowFilter } from "./compare";

const bar = (t: number, c: number, o = c): Bar => ({ t, o, h: Math.max(o, c), l: Math.min(o, c), c });
const M = 60_000;

describe("align (TASK 6)", () => {
  it("puts every series on one timestamp grid", () => {
    const a = align([{ id: "A", bars: [bar(0, 10), bar(M, 11), bar(2 * M, 12)] }, { id: "B", bars: [bar(M, 20), bar(3 * M, 21)] }], 0);
    expect(a.t).toEqual([0, M, 2 * M, 3 * M]);
    expect(a.series[0].bars.map((b) => b?.c ?? null)).toEqual([10, 11, 12, null]);
    expect(a.series[1].bars.map((b) => b?.c ?? null)).toEqual([null, 20, null, 21]);
  });

  it("forward-fills at most one bar and marks it", () => {
    const a = align([{ id: "A", bars: [0, 1, 2, 3, 4, 5].map((i) => bar(i * M, i)) }, { id: "B", bars: [bar(0, 100), bar(M, 101), bar(5 * M, 105)] }]);
    const b = a.series[1];
    expect(b.bars.map((x) => x?.c ?? null)).toEqual([100, 101, 101, null, null, 105]);
    expect(b.filled).toEqual([false, false, true, false, false, false]);
    expect(b.bars[2]).toMatchObject({ o: 101, h: 101, l: 101, c: 101 });        // flat: no invented range
    expect(a.series[0].filled.every((f) => !f)).toBe(true);
  });

  it("never fills before a series' first bar", () => {
    const a = align([{ id: "A", bars: [bar(0, 1), bar(M, 2)] }, { id: "B", bars: [bar(M, 50)] }]);
    expect(a.series[1].bars[0]).toBeNull();
  });
});

describe("normalisation", () => {
  const bars = [bar(0, 200), bar(M, 210), null, bar(3 * M, 190)];
  it("absolute / % change from start / rebased to 100", () => {
    expect(normalise(bars, "abs")).toEqual([200, 210, null, 190]);
    expect(normalise(bars, "pct")).toEqual([0, 5, null, -5]);
    expect(normalise(bars, "rebased")).toEqual([100, 105, null, 95]);
  });
  it("uses the first value in the visible window as the base", () => {
    expect(normalise(bars, "rebased", 1).map((v) => (v === null ? null : Math.round(v * 100) / 100))).toEqual([95.24, 100, null, 90.48]);
  });
  it("candles are normalised with the same base", () => {
    expect(normBar({ t: 0, o: 200, h: 220, l: 180, c: 210 }, 200, "pct")).toMatchObject({ o: 0, h: 10, l: -10, c: 5 });
    expect(normBar({ t: 0, o: 1, h: 1, l: 1, c: 1 }, 0, "pct")).toBeNull();
  });
});

describe("difference and ratio", () => {
  const fut = [bar(0, 24580), bar(M, 24600), null, bar(3 * M, 24400)];
  const idx = [bar(0, 24450), bar(M, 24500), bar(2 * M, 24510), bar(3 * M, 24450)];
  it("A - B in points", () => {
    expect(difference(fut, idx, "pts")).toEqual([130, 100, null, -50]);
  });
  it("A - B in % of B", () => {
    const d = difference(fut, idx, "pct").map((v) => (v === null ? null : Math.round(v * 1000) / 1000));
    expect(d).toEqual([0.532, 0.408, null, -0.204]);
  });
  it("A / B", () => {
    const r = ratio(fut, idx).map((v) => (v === null ? null : Math.round(v * 1e5) / 1e5));
    expect(r).toEqual([1.00532, 1.00408, null, 0.99796]);
    expect(ratio([bar(0, 1)], [bar(0, 0)])).toEqual([null]);
  });
});

describe("time helpers", () => {
  const ist = (h: number, m: number) => Date.UTC(2026, 10, 30, h, m) - 19_800_000;     // h:m IST on 30 Nov 2026
  it("intraday window in IST", () => {
    expect(inWindow(ist(9, 15), "09:15", "15:30")).toBe(true);
    expect(inWindow(ist(15, 31), "09:15", "15:30")).toBe(false);
    const a = align([{ id: "A", bars: [bar(ist(9, 0), 1), bar(ist(10, 0), 2), bar(ist(16, 0), 3)] }]);
    expect(windowFilter(a, "09:15", "15:30").t).toEqual([ist(10, 0)]);
  });
  it("presets: today from IST midnight, 5D counts weekdays", () => {
    const now = ist(11, 0);                                                    // Monday 30 Nov 2026
    expect(presetRange("today", now)).toEqual({ from: ist(0, 0), to: now });
    const five = presetRange("5d", now).from;                                  // Mon + Fri Thu Wed Tue -> Tue 24 Nov
    expect(new Date(five + 19_800_000).toISOString().slice(0, 10)).toBe("2026-11-24");
    expect(presetRange("2d", now).from).toBe(ist(0, 0) - 3 * 86_400_000);       // Mon + Fri (skips the weekend)
  });
  it("live candle merge and lazy-load merge", () => {
    const bs = [bar(0, 1), bar(M, 2)];
    expect(mergeLive(bs, bar(M, 3)).map((b) => b.c)).toEqual([1, 3]);
    expect(mergeLive(bs, bar(2 * M, 4)).map((b) => b.c)).toEqual([1, 2, 4]);
    expect(mergeBars(bs, [bar(-M, 0), bar(0, 99)]).map((b) => b.c)).toEqual([0, 1, 2]);
  });
});

describe("price axes in Absolute mode", () => {
  it("similar series share an axis, very different ones get their own", async () => {
    const { scaleIds } = await import("./compare");
    expect(scaleIds([24775, 24645])).toEqual(["right", "right"]);                 // future + index: one axis
    expect(scaleIds([24775, 60400, 3100, 24600])).toEqual(["right", "left", "s2", "right"]);
    expect(scaleIds([null, 100])).toEqual(["right", "left"]);
  });
});
