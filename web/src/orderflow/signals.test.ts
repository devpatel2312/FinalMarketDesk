import { describe, expect, it } from "vitest";
import { type AlgoSignals, type AlgoTrade, signalMarkers, signalStatus } from "./signals";

const trade = (o: Partial<AlgoTrade>): AlgoTrade => ({ side: "TOP", action: "SELL", line: 25100, entry_time: 60_000, entry: 25090, target: 24900,
  exit_time: 180_000, exit: 24895, result: "TARGET", points: 195, ...o });
const sig = (trades: AlgoTrade[], notes: AlgoSignals["notes"] = []): AlgoSignals => ({ trades, notes, history: { state: "done", error: null }, until: 1 });
const at = (ms: number) => Math.floor(ms / 60_000) as never;

describe("algo signals", () => {
  it("puts a sell above its candle and the result below, in time order", () => {
    const m = signalMarkers(sig([trade({}), trade({ action: "BUY", side: "BOTTOM", entry_time: 120_000, result: "OPEN", points: -5 })]), at);
    expect(m.map((x) => [x.time, x.position, x.shape, x.text])).toEqual([
      [1, "aboveBar", "arrowDown", "SELL 25,090"], [2, "belowBar", "arrowUp", "BUY 25,090"], [3, "belowBar", "circle", "Target +195"]]);
    expect(signalMarkers(null, at)).toEqual([]);
  });
  it("says what it is doing", () => {
    expect(signalStatus(sig([trade({ result: "OPEN", points: 40 })]))).toEqual({ text: "SELL from 25,090 \u2192 target 24,900 \u00b7 now +40", tone: "sell" });
    expect(signalStatus(sig([], [{ side: "TOP", time: 1, line: 25100, beyond: 3, outcome: "WATCHING" }])).text).toContain("close back below");
    expect(signalStatus(sig([trade({})])).text).toBe("Algo: waiting for an expected line");
  });
});
