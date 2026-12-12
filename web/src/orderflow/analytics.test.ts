// Analytics on the REAL recorded BTC replay session (same fixture as state.test.ts) plus hand-checked cases.
import { describe, expect, it } from "vitest";
import fx from "./__fixtures__/replay_btc.json";
import { cumulativeDelta, developingPoc, srZones, VALUE_AREA, volumeProfile } from "./analytics";
import { OrderFlowState } from "./state";
import type { ChartCandle, Diff, FpCell, LadderRow, Snapshot, Status } from "./types";

const msgs = fx.messages as unknown as (Snapshot | Diff | Status)[];
function replayed(): OrderFlowState {
  const st = new OrderFlowState();
  for (const m of msgs) {
    if (m.type === "snapshot") st.applySnapshot(m, 0);
    else if (m.type === "diff") st.applyDiff(m, 0);
  }
  return st;
}
const cell = (bull: number, bear: number): FpCell => ({ bull, bear, bull_qty: 0, bear_qty: 0, trades: 1, unknown: 0,
  ask_orders: 0, bid_orders: 0, cancel_qty: 0, cancel_dq: 0, imb: null });
const candle = (t: number, cells: Record<string, FpCell>, delta = 0): ChartCandle =>
  ({ t, o: 1, h: 1, l: 1, c: 1, status: "captured", cells, delta });

describe("volumeProfile", () => {
  it("matches the footprint totals of the recorded session", () => {
    const st = replayed();
    const withCells = st.candles.filter((c) => c.status !== "no_orderflow" && c.cells && Object.keys(c.cells).length);
    expect(withCells.length).toBeGreaterThan(0);
    const vp = volumeProfile(st.candles, 0, st.candles.length - 1);
    let sum = 0;
    for (const c of withCells) for (const k in c.cells!) sum += c.cells![k].bull + c.cells![k].bear;
    expect(vp.total).toBeCloseTo(sum, 6);
    if (!vp.total) return;                            // this recording's cells carry cancellations only, no trades
    expect(vp.rows.find((r) => r.price === vp.poc)!.total).toBe(vp.max);
    const inVa = vp.rows.filter((r) => r.price >= vp.val! && r.price <= vp.vah!).reduce((a, r) => a + r.total, 0);
    expect(inVa).toBeGreaterThanOrEqual(vp.total * VALUE_AREA - 1e-9);
    expect(vp.val!).toBeLessThanOrEqual(vp.poc!);
    expect(vp.vah!).toBeGreaterThanOrEqual(vp.poc!);
  });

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
  it("ends at the sum of the recorded session's candle deltas (single day)", () => {
    const st = replayed();
    const cd = cumulativeDelta(st.candles, 0);
    const days = new Set(st.candles.map((c) => Math.floor(c.t / day)));
    if (days.size === 1) {
      const sum = st.candles.filter((c) => c.status !== "no_orderflow").reduce((a, c) => a + (c.delta ?? 0), 0);
      expect(cd[cd.length - 1]).toBeCloseTo(sum, 6);
    }
    expect(cd.length).toBe(st.candles.length);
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
  it("finds zones on the recorded ladder", () => {
    const st = replayed();
    const z = srZones(st.ladder.values(), st.bucket!);
    expect(z.length).toBeGreaterThan(0);
    for (const x of z) expect(x.hi).toBeGreaterThan(x.lo);
  });
});
