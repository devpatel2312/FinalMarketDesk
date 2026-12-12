// OrderFlowState on REAL server messages (a replay of a recorded live Binance BTC session).
import { describe, expect, it } from "vitest";
import fx from "./__fixtures__/replay_btc.json";
import { compact, OrderFlowState } from "./state";
import type { ChartCandle, Diff, FpCandle, LadderRow, Snapshot, Status } from "./types";

const msgs = fx.messages as unknown as (Snapshot | Diff | Status)[];
const snap = msgs.find((m) => m.type === "snapshot") as Snapshot;
const diffs = msgs.filter((m) => m.type === "diff") as Diff[];

describe("OrderFlowState", () => {
  it("applies the snapshot", () => {
    const st = new OrderFlowState();
    st.applySnapshot(snap, 0);
    expect(st.ladder.size).toBe(snap.ladder.length);
    expect(st.bucket).toBe(50);
    expect(st.state).toBe("REPLAY");
    expect(st.summaryV).toBeGreaterThan(0);
    for (const r of snap.ladder) expect(r[0] % 50).toBe(0);
  });

  it("diffs reproduce the server ladder exactly (independent reference)", () => {
    const st = new OrderFlowState(400, 1500);
    st.applySnapshot(snap, 0);
    const ref = new Map<number, LadderRow>(snap.ladder.map((r) => [r[0], r]));
    let t = 0;
    for (const d of diffs) {
      t += 100;
      st.applyDiff(d, t);
      d.ladder?.u.forEach((r) => ref.set(r[0], r));
      d.ladder?.d.forEach((p) => ref.delete(p));
    }
    expect([...st.ladder.entries()].sort((a, b) => a[0] - b[0])).toEqual([...ref.entries()].sort((a, b) => a[0] - b[0]));
  });

  it("flashes changed buckets and fades removed ones, then stops animating", () => {
    const st = new OrderFlowState(400, 1500);
    st.applySnapshot(snap, 0);
    const d = diffs.find((x) => x.ladder && (x.ladder.u.length || x.ladder.d.length))!;
    st.applyDiff(d, 1000);
    if (d.ladder!.u.some((r) => { const o = snap.ladder.find((s) => s[0] === r[0]); return !o || o[1] !== r[1] || o[2] !== r[2]; })) {
      expect(st.flashAt.size).toBeGreaterThan(0);
    }
    for (const p of d.ladder!.d) expect(st.fading.has(p)).toBe(true);
    expect(st.animating(1001)).toBe(true);
    expect(st.animating(1000 + 1501)).toBe(false);
    expect(st.fading.size).toBe(0);
  });

  it("merges live footprint candles into REST candles", () => {
    const st = new OrderFlowState();
    st.setCandles(fx.candles as unknown as ChartCandle[]);
    const n = st.candles.length;
    const v0 = st.candlesV;
    const fps = diffs.flatMap((d) => d.fp ?? []) as FpCandle[];
    expect(fps.length).toBeGreaterThan(0);
    for (const fp of fps) st.applyDiff({ type: "diff", t: 0, fp: [fp] });
    const last = fps[fps.length - 1];
    const c = st.candles.find((x) => x.t === last.t)!;
    expect(c.cells).toEqual(last.cells);
    expect(c.delta).toBe(last.delta);
    expect(st.candles.length).toBeGreaterThanOrEqual(n);
    expect(st.candles.every((x, i) => i === 0 || x.t > st.candles[i - 1].t)).toBe(true);
    expect(st.lastCandleV + st.candlesV).toBeGreaterThan(v0);
  });

  it("scales bars by the visible max only", () => {
    const st = new OrderFlowState();
    st.applySnapshot(snap, 0);                          // replay snapshot arrives before the first books
    diffs.forEach((d, i) => st.applyDiff(d, i));
    const rows = [...st.ladder.values()];
    expect(rows.length).toBeGreaterThan(50);
    const prices = rows.map((r) => r[0]).sort((a, b) => a - b);
    const mid = prices[Math.floor(prices.length / 2)];
    const all = st.ladderMax(-Infinity, Infinity);
    const near = st.ladderMax(mid - 500, mid + 500);
    expect(all).toBe(Math.max(...rows.map((r) => Math.max(r[1], r[2]))));
    expect(near).toBeLessThanOrEqual(all);
    expect(near).toBe(Math.max(...rows.filter((r) => r[0] >= mid - 500 && r[0] <= mid + 500).map((r) => Math.max(r[1], r[2]))));
  });

  it("status keeps the market-closed snapshot time", () => {
    const st = new OrderFlowState();
    st.applyStatus({ type: "status", state: "MARKET_CLOSED", snapshot_ts: 1796984099999 });
    expect(st.state).toBe("MARKET_CLOSED");
    expect(st.snapshotTs).toBe(1796984099999);
    st.applyStatus({ type: "status", state: "REPLAY_DONE", snapshot_ts: null });
    expect(st.state).toBe("MARKET_CLOSED");      // REPLAY_* notices do not replace the market state
  });
});

describe("compact", () => {
  it("formats cell and bar labels", () => {
    expect(compact(0)).toBe("0");
    expect(compact(0.007)).toBe("0.01");
    expect(compact(4.5)).toBe("4.5");
    expect(compact(1234)).toBe("1.2k");
    expect(compact(-25_400)).toBe("-25k");
    expect(compact(186_990_094)).toBe("187M");
    expect(compact(2_500_000)).toBe("2.5M");
  });
});

describe("candle profiles", () => {
  it("keeps the newest profile per candle from snapshot, diffs and REST", () => {
    const st = new OrderFlowState();
    st.applySnapshot(snap, 0);
    const withProfile = diffs.filter((d) => (d as { profile?: unknown[] }).profile?.length);
    expect(withProfile.length).toBeGreaterThan(0);
    const v0 = st.profileV;
    for (const d of diffs) st.applyDiff(d, 0);
    expect(st.profileV).toBeGreaterThan(v0);
    const last = withProfile[withProfile.length - 1] as { profile: { t: number; TOTAL: unknown }[] };
    const p = last.profile[last.profile.length - 1];
    expect(st.profiles.get(p.t)?.TOTAL).toEqual(p.TOTAL);           // newest version wins
    const rest = (fx as { profiles: { t: number }[] }).profiles;
    st.applyProfiles(rest as never);
    for (const r of rest) expect(st.profiles.has(r.t)).toBe(true);
    for (const x of st.profiles.values()) {                          // sections and verdict always present
      expect(Object.keys(x)).toEqual(expect.arrayContaining(["CE", "PE", "TOTAL", "verdict", "price"]));
    }
  });
});
