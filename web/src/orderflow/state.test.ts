import { describe, expect, it } from "vitest";
import { OrderFlowState, pendingCandles } from "./state";
import type { Diff, FpCandle } from "./types";

const fp = (t: number, c: number) => ({ t, tf: "1m", status: "captured", o: 100, h: Math.max(100, c), l: Math.min(100, c), c,
  volume: 0, delta: 0, poc: null, cells: {} }) as unknown as FpCandle;
const diff = (...f: FpCandle[]) => ({ type: "diff", t: 0, fp: f }) as Diff;

describe("pendingCandles", () => {
  it("returns every candle that arrived while the render loop was paused, plus the last drawn one", () => {
    const st = new OrderFlowState();
    st.applyDiff(diff(fp(1, 101)), 0);
    const drawn = st.candles.length, whole = st.candlesV;
    st.applyDiff(diff(fp(1, 105)), 0);              // final tick of the drawn candle
    st.applyDiff(diff(fp(2, 102)), 0);
    st.applyDiff(diff(fp(3, 103)), 0);
    expect(st.candlesV).toBe(whole);                // no full redraw is requested
    expect(pendingCandles(st.candles, drawn).map((c) => [c.t, c.c])).toEqual([[1, 105], [2, 102], [3, 103]]);
  });
  it("returns only the live candle when nothing was missed", () => {
    const st = new OrderFlowState();
    st.applyDiff(diff(fp(1, 101), fp(2, 102)), 0);
    expect(pendingCandles(st.candles, 2).map((c) => c.t)).toEqual([2]);
    expect(pendingCandles([], 0)).toEqual([]);
  });
});
