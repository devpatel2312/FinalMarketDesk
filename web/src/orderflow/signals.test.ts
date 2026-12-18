import { describe, expect, it } from "vitest";
import { algoSettings } from "../components/AlgoSettings";
import { type AlgoSignals, type AlgoTrade, eventsText, signalMarkers, signalStatus } from "./signals";

const ev = { support: { state: "WTT", origin: null }, resistance: { state: "STRONG", origin: "TOP" } } as const;
const trade = (o: Partial<AlgoTrade>): AlgoTrade => ({ action: "SELL", kind: "LEVEL", line: 25100, ...ev, entry_time: 60_000, entry: 25101, target: 24900, stop: null,
  exit_time: 180_000, exit: 24895, result: "TARGET", points: 206, best: 206, worst: 0, ...o });
const sig = (trades: AlgoTrade[], now: AlgoSignals["now"] = { buy: false, sell: false }): AlgoSignals => ({ trades, notes: [], now, history: { state: "done", error: null }, until: 1 });
const at = (ms: number) => Math.floor(ms / 60_000) as never;

describe("algo signals", () => {
  it("puts a sell above its candle and the result below, in time order, with the line", () => {
    const m = signalMarkers(sig([trade({}), trade({ action: "BUY", kind: "WEAK", entry_time: 120_000, result: "OPEN", points: -5 })]), at);
    expect(m.map((x) => [x.time, x.position, x.shape, x.text])).toEqual([
      [1, "aboveBar", "arrowDown", "SELL 25,101 Resistance"], [2, "belowBar", "arrowUp", "BUY 25,101 S WTT"], [3, "belowBar", "circle", "Target +206"]]);
    expect(signalMarkers(null, at)).toEqual([]);
  });
  it("says what it is doing", () => {
    expect(signalStatus(sig([trade({ result: "OPEN", points: 40, stop: 25131 })]))).toEqual({ text: "SELL from 25,101 \u2192 target 24,900 \u00b7 stop 25,131 \u00b7 now +40", tone: "sell" });
    expect(signalStatus(sig([trade({})])).text).toContain("do not agree");
    expect(signalStatus(sig([], { buy: true, sell: false })).text).toContain("waiting for a support line");
    expect(signalStatus(sig([], null)).text).toContain("waiting for support and resistance");
  });
  it("names the events", () => {
    expect(eventsText(ev)).toBe("WTT Sup (Bullish) / Res (Strong) Shifted from Top (Blood Bath)");
  });
  it("keeps points per instrument and shares the chart's own %", () => {
    const p = { algo: {}, algoPoints: { NIFTY: { target_points: 50, stop_points: 25, min_space: 0 } }, weaknessBase: 45, srRise: 7 };
    expect(algoSettings(p, "NIFTY")).toMatchObject({ check: "both", target_points: 50, stop_points: 25, weakness_base: 45, rise: 7 });
    expect(algoSettings(p, "CRUDEOIL")).toMatchObject({ target_points: 0, stop_points: 0 });
  });
});
