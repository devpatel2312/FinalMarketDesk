// Order-flow analytics on hand-checked cases (a recorded NSE session fixture can be added later).
import { describe, expect, it } from "vitest";
import { cumulativeDelta, developingPoc, srZones, volumeProfile } from "./analytics";
import type { ChartCandle, FpCell, LadderRow } from "./types";

const cell = (bull: number, bear: number): FpCell => ({ bull, bear, bull_qty: 0, bear_qty: 0, trades: 1, unknown: 0,
  ask_orders: 0, bid_orders: 0, cancel_qty: 0, cancel_dq: 0, imb: null });
const candle = (t: number, cells: Record<string, FpCell>, delta = 0): ChartCandle =>
  ({ t, o: 1, h: 1, l: 1, c: 1, status: "captured", cells, delta });

describe("volumeProfile", () => {

  it("grows the value area towards the larger neighbour", () => {
    const vp = volumeProfile([candle(0, { 100: cell(5, 5), 110: cell(40, 0), 120: cell(30, 0), 130: cell(20, 0) })], 0, 0);
    expect(vp.poc).toBe(110);
    expect([vp.val, vp.vah]).toEqual([110, 120]);      // 70 of 100 -> POC + 120
  });

  it("is empty without footprint", () => {
    expect(volumeProfile([], 0, 5)).toMatchObject({ poc: null, vah: null, val: null, total: 0 });
  });
});

describe("developingPoc / cumulativeDelta", () => {
  const day = 86_400_000;
  const cs = [candle(0, { 100: cell(10, 0) }, 4), candle(60_000, { 110: cell(30, 0) }, -10),
    { ...candle(120_000, {}, 99), status: "no_orderflow" as const }, candle(day, { 90: cell(1, 1) }, 2)];
  it("moves the developing POC and resets per session", () => {
    expect(developingPoc(cs, 0)).toEqual([100, 110, 110, 90]);
  });
  it("accumulates delta, skips candles without order flow, resets per session", () => {
    expect(cumulativeDelta(cs, 0)).toEqual([4, -6, -6, 2]);
  });
});

describe("srZones", () => {
  it("takes the strongest buckets per side and merges neighbours", () => {
    const rows: LadderRow[] = [
      [100, 0, 50, 0, 0, 0, 0], [105, 0, 45, 0, 0, 0, 0], [130, 0, 10, 0, 0, 0, 0],
      [200, 80, 0, 0, 0, 0, 0], [220, 60, 0, 0, 0, 0, 0],
    ];
    const z = srZones(rows, 5);
    expect(z.filter((x) => x.kind === "support")).toEqual([{ kind: "support", lo: 100, hi: 110, dq: 95, rank: 1 }]);
    expect(z.filter((x) => x.kind === "resistance").map((x) => x.lo)).toEqual([200, 220]);
  });
});
