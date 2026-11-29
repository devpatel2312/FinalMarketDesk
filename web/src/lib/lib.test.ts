import { describe, expect, it } from "vitest";
import { isPlaceholder } from "./analytics";
import { findLevel, levelRange } from "./levels";
import { bucketStart, type Candle, IST_OFFSET_MS, MAX_CANDLES, mergeCandle, mergeTick, prepend, rsi, sma, vwap } from "./candles";
import { applyChainDiff } from "./chainDiff";
import { frameChain, maxPain, valueAt } from "./chainCalc";
import { barWidths, cumulative, depthStats, heatmapGrid, type Level, scale } from "./depth";
import { compactIndian, indian, pct } from "./format";
import { clampThreshold, columnStats, mark, percentOfMax } from "./highlight";
import { aggregate, netOiChange } from "./totals";

describe("Indian number formatting", () => {
  it("groups by lakh and crore", () => {
    expect(indian(225469)).toBe("2,25,469");
    expect(indian(12345678)).toBe("1,23,45,678");
    expect(indian(999)).toBe("999");
    expect(indian(1000)).toBe("1,000");
    expect(indian(-1234567.891, 2)).toBe("-12,34,567.89");
    expect(indian(0)).toBe("0");
    expect(indian(null)).toBe("—");
    expect(indian(NaN)).toBe("—");
  });
  it("compact units and percentages", () => {
    expect(compactIndian(12_500_000)).toBe("1.25 Cr");
    expect(compactIndian(340_000)).toBe("3.40 L");
    expect(pct(85.2)).toBe("+85.20%");
    expect(pct(-3)).toBe("-3.00%");
  });
});

describe("highlight logic", () => {
  const vals = [100, 80, 74.9, null, 75, -90];
  const s = columnStats(vals);
  const o = { enabled: true, maxOn: true, nearOn: true, threshold: 75 };
  it("finds the max by absolute value", () => { expect(s.max).toBe(100); expect(s.maxIndex).toBe(0); });
  it("max is blue (100%), >= threshold is yellow, blue beats yellow", () => {
    expect(mark(100, 0, s, o)).toBe("max");
    expect(percentOfMax(100, s)).toBe(100);
    expect(mark(80, 1, s, o)).toBe("near");
    expect(mark(75, 4, s, o)).toBe("near");                 // threshold is inclusive
    expect(mark(74.9, 2, s, o)).toBeNull();
    expect(mark(-90, 5, s, o)).toBe("near");                // negative OI change uses |value|
    expect(percentOfMax(85.2, s)).toBeCloseTo(85.2);
  });
  it("toggles", () => {
    expect(mark(100, 0, s, { ...o, maxOn: false })).toBe("near");
    expect(mark(80, 1, s, { ...o, nearOn: false })).toBeNull();
    expect(mark(100, 0, s, { ...o, enabled: false })).toBeNull();
    expect(mark(80, 1, s, { ...o, threshold: 85 })).toBeNull();
  });
  it("threshold is clamped to 50-99", () => {
    expect(clampThreshold(10)).toBe(50); expect(clampThreshold(120)).toBe(99); expect(clampThreshold(NaN)).toBe(75);
  });
  it("empty columns never highlight", () => {
    const e = columnStats([null, 0, 0]);
    expect(mark(0, 1, e, o)).toBeNull();
  });
});

describe("totals", () => {
  it("sums quantities and averages greeks, skipping blanks", () => {
    expect(aggregate([1, 2, null, 3], "sum")).toBe(6);
    expect(aggregate([10, 20, undefined], "avg")).toBe(15);
    expect(aggregate([null], "sum")).toBeNull();
    expect(netOiChange(-100, 250)).toBe(350);
  });
});

describe("live tick into candle merge", () => {
  const T0 = 1_764_300_000_000 - (1_764_300_000_000 % 60_000);
  it("updates the open candle and opens new buckets", () => {
    const cs: Candle[] = [{ t: T0, o: 10, h: 11, l: 9, c: 10, v: 5 }];
    mergeTick(cs, T0 + 30_000, 12, "1m", IST_OFFSET_MS, 2);
    expect(cs[0]).toEqual({ t: T0, o: 10, h: 12, l: 9, c: 12, v: 7 });
    mergeTick(cs, T0 + 60_000, 8, "1m", IST_OFFSET_MS, 1);
    expect(cs.length).toBe(2); expect(cs[1].o).toBe(8);
    mergeTick(cs, T0 + 1_000, 100, "1m");                  // late tick ignored
    expect(cs[0].h).toBe(12);
  });
  it("merges a server candle that started mid-bucket", () => {
    const cs: Candle[] = [{ t: T0, o: 10, h: 11, l: 9, c: 10, v: 5 }];
    mergeCandle(cs, { t: T0, o: 10.5, h: 13, l: 10, c: 12, v: 9 });
    expect(cs[0]).toMatchObject({ o: 10, h: 13, l: 9, c: 12, v: 9 });
  });
  it("daily buckets start at IST midnight for India, UTC for crypto", () => {
    expect((bucketStart(T0, "1d") + IST_OFFSET_MS) % 86_400_000).toBe(0);
    expect(bucketStart(T0, "1d", 0) % 86_400_000).toBe(0);
  });
  it("caps at 5,000 candles when prepending older pages", () => {
    const cur = Array.from({ length: 4000 }, (_, i) => ({ t: 10_000 + i, o: 1, h: 1, l: 1, c: 1 }));
    const older = Array.from({ length: 2000 }, (_, i) => ({ t: 5_000 + i, o: 1, h: 1, l: 1, c: 1 }));
    const m = prepend(cur, older);
    expect(m.length).toBe(MAX_CANDLES); expect(m[0].t).toBe(5_000);
  });
  it("indicators", () => {
    expect(sma([1, 2, 3, 4], 2)).toEqual([null, 1.5, 2.5, 3.5]);
    const r = rsi(Array.from({ length: 20 }, (_, i) => i), 14);
    expect(r[14]).toBe(100);
    const v = vwap([{ t: T0, o: 1, h: 3, l: 1, c: 2, v: 10 }, { t: T0 + 60_000, o: 2, h: 4, l: 2, c: 3, v: 10 }]);
    expect(v[1]).toBeCloseTo(2.5);
  });
});

describe("depth chart math", () => {
  const bids: Level[] = [[99, 10, 1], [98, 20, 2]];
  const asks: Level[] = [[101, 5, 1], [102, 15, 3]];
  it("spread, mid, imbalance", () => {
    const s = depthStats(bids, asks);
    expect(s.spread).toBe(2); expect(s.mid).toBe(100); expect(s.imbalancePct).toBeCloseTo(20);
    expect(s.spreadBps).toBeCloseTo(200);
  });
  it("cumulative curves from the best price outward", () => {
    const c = cumulative(bids, asks);
    expect(c.bids).toEqual([[99, 10], [98, 30]]);
    expect(c.asks).toEqual([[101, 5], [102, 20]]);
  });
  it("bar widths relative to the biggest level", () => {
    expect(barWidths(bids, asks)).toEqual({ bids: [0.5, 1], asks: [0.25, 0.75] });
  });
  it("scale and heatmap grid", () => {
    expect(scale(5, 0, 10, 0, 100)).toBe(50);
    expect(scale(5, 5, 5, 0, 100)).toBe(50);
    const g = heatmapGrid([{ ts: 1, bids, asks }], 4);
    expect(g.lo).toBe(98); expect(g.hi).toBe(102);
    expect(g.cells[0].reduce((a, b) => a + b, 0)).toBe(50);
  });
});

describe("chain diff + history frames", () => {
  const leg = (oi: number) => ({ id: "x", ltp: 1, oi, chg_from_open: { iv: 0 } } as any);
  const chain: any = { rows: [{ strike: 100, ce: leg(10), pe: leg(20) }, { strike: 110, ce: leg(5), pe: null }], totals: {}, analytics: {} };
  it("applies changed cells only and reports direction", () => {
    const { chain: c, changed } = applyChainDiff(chain, { rows: { "100": { ce: { oi: 12, "chg_from_open.iv": 1.5 } } }, head: { spot: 101 } });
    const ce: any = c.rows[0].ce;
    expect(ce.oi).toBe(12); expect(ce.chg_from_open.iv).toBe(1.5);
    expect(c.rows[1]).toBe(chain.rows[1]);                 // untouched rows keep identity
    expect(changed.get("100|ce|oi")).toBe(1); expect((c as any).spot).toBe(101);
  });
  it("valueAt forward-fills", () => {
    const s = { t: [10, 20], ltp: [1, 2] };
    expect(valueAt(s, 5)).toBeNull(); expect(valueAt(s, 15)).toEqual({ ltp: 1 }); expect(valueAt(s, 99)).toEqual({ ltp: 2 });
  });
  it("max pain matches the server implementation", () => {
    const rows: any = [{ strike: 100, ce: { oi: 50 }, pe: { oi: 300 } }, { strike: 110, ce: { oi: 200 }, pe: { oi: 100 } },
      { strike: 120, ce: { oi: 400 }, pe: { oi: 10 } }];
    expect(maxPain(rows)).toBe(110);
  });
  it("builds a frame with anchor changes", () => {
    const h = { symbol: "NIFTY", expiry: "2026-12-01", spot: { t: [0], ltp: [105] },
      contracts: [{ id: "c", strike: 100, type: "CE", lot: 75 }],
      series: { c: { t: [0], ltp: [8], oi: [120], iv: [12] } }, anchors: { c: { day_open: { ltp: 6, oi: 100, iv: 11 }, prev_close: { ltp: 5, oi: 90 } } } };
    const f = frameChain(h, 1);
    const ce = f.rows[0].ce!;
    expect(ce.chg_from_open!.ltp).toBe(2); expect(ce.oi_chg).toBe(30); expect(ce.intrinsic).toBe(5); expect(ce.time_value).toBe(3);
    expect(f.atm).toBe(100); expect(f.lot_size).toBe(75);
  });
});

describe("analytics formatter", () => {
  it("renders stubs neutrally", () => {
    expect(isPlaceholder("NIFTY - scenario formula to supply")).toBe(true);
  });
});

describe("support / resistance levels", () => {
  // strikes 25400..26100 step 100, ATM 25700
  const mk = (ce: number[], pe: number[]) => ce.map((v, i) => ({ strike: 25400 + i * 100, ce: { volume: v, oi: v } as any, pe: { volume: pe[i], oi: pe[i] } as any }));
  it("range: calls from one strike below ATM upward, puts from one strike above ATM downward", () => {
    const ks = [25400, 25500, 25600, 25700, 25800, 25900];
    expect(levelRange(ks, 25700, "ce")).toEqual([25600, 25700, 25800, 25900]);
    expect(levelRange(ks, 25700, "pe")).toEqual([25400, 25500, 25600, 25700, 25800]);
  });
  it("resistance ignores deep ITM calls below ATM-1", () => {
    //            25400 25500 25600 25700 25800 25900 26000 26100
    const rows = mk([999, 500, 10, 100, 40, 30, 20, 10], [0, 0, 0, 0, 0, 0, 0, 0]);
    const r = findLevel(rows, "ce", "volume", 25700)!;
    expect(r.strike).toBe(25700); expect(r.type).toBe("strong"); expect(r.weakStrike).toBeNull();
  });
  it("WTT when the 2nd highest (>= 75%) is above the level", () => {
    const rows = mk([0, 0, 10, 100, 40, 30, 80, 10], [0, 0, 0, 0, 0, 0, 0, 0]);
    const r = findLevel(rows, "ce", "volume", 25700)!;
    expect(r.strike).toBe(25700); expect(r.type).toBe("wtt"); expect(r.weakStrike).toBe(26000); expect(r.weakPct).toBe(80);
  });
  it("WTB when the 2nd highest (>= 75%) is below the level", () => {
    const rows = mk([0, 0, 75, 20, 100, 30, 20, 10], [0, 0, 0, 0, 0, 0, 0, 0]);
    const r = findLevel(rows, "ce", "oi", 25700)!;
    expect(r.strike).toBe(25800); expect(r.type).toBe("wtb"); expect(r.weakStrike).toBe(25600);
  });
  it("74.9% stays strong; ties go to the strike closest to ATM", () => {
    const rows = mk([0, 0, 0, 100, 74.9, 0, 0, 100], [0, 0, 0, 0, 0, 0, 0, 0]);
    const r = findLevel(rows, "ce", "oi", 25700)!;
    expect(r.strike).toBe(25700);            // 25700 and 26100 tie at 100 -> closest to ATM
    expect(r.type).toBe("wtt"); expect(r.weakStrike).toBe(26100);   // the tied one is 100% >= 75%
    const r2 = findLevel(mk([0, 0, 0, 100, 74.9, 0, 0, 0], [0, 0, 0, 0, 0, 0, 0, 0]), "ce", "oi", 25700)!;
    expect(r2.type).toBe("strong");
  });
  it("support uses puts from one strike above ATM downward", () => {
    //                                    25400 25500 25600 25700 25800 25900 26000 26100
    const rows = mk([0, 0, 0, 0, 0, 0, 0, 0], [80, 100, 30, 20, 10, 999, 0, 0]);
    const s = findLevel(rows, "pe", "oi", 25700)!;
    expect(s.strike).toBe(25500);            // 25900 put is outside the range (ATM+2)
    expect(s.type).toBe("wtb"); expect(s.weakStrike).toBe(25400);
    const s2 = findLevel(mk([0, 0, 0, 0, 0, 0, 0, 0], [10, 100, 30, 20, 90, 0, 0, 0]), "pe", "volume", 25700)!;
    expect(s2.type).toBe("wtt"); expect(s2.weakStrike).toBe(25800);
  });
});
