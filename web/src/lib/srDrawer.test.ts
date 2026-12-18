import { expect, it } from "vitest";
import type { SREvent } from "./sr";
import { describe as about, tableRows } from "./srEvents";

const ev = (ts: number, side: "S" | "R", more: Partial<SREvent> = {}): SREvent =>
  ({ ts, side, strike: 23900, state: "STRONG", origin: null, prev: null, challenger: null, pct: null, metric: "oi", rises: null, ...more });

it("shows one side, newest first", () => {
  expect(tableRows([ev(1, "S"), ev(5, "S"), ev(7, "R"), ev(9, "S")], "S", 5).map((e) => e.ts)).toEqual([9, 5, 1]);
});

it("keeps only the rows of the chosen rise; of one second the later row is on top", () => {
  const rows = [ev(1, "S"), ev(2, "S", { rises: [3, 4, 5] }), ev(3, "S", { rises: [6, 7] }), ev(3, "S", { strike: 24000 })];
  expect(tableRows(rows, "S", 5).map((e) => e.ts)).toEqual([3, 2, 1]);
  expect(tableRows(rows, "S", 7).map((e) => [e.ts, e.strike])).toEqual([[3, 24000], [3, 23900], [1, 23900]]);
});

it("names all 11 events of each side with their signal", () => {
  const all = (side: "S" | "R") => [[null, "STRONG"], [null, "WTT"], [null, "WTB"],
    ...(["TOP", "BOTTOM"] as const).flatMap((o) => ["SHIFT", "STRONG", "WTT", "WTB"].map((s) => [o, s]))]
    .map(([origin, state]) => { const d = about({ side, origin, state } as SREvent); return `${d.name}: ${d.signal}`; });
  const same = (s: string) => [`WTT ${s}: Bullish`, `WTB ${s}: Bearish`,
    `${s} Shifted from Top: 2× Bearish`, `${s} (Strong) Shifted from Top: Blood Bath`, `${s} (WTT) Shifted from Top: Bullish`, `${s} (WTB) Shifted from Top: 2× Blood Bath`,
    `${s} Shifted from Bottom: 2× Bullish`, `${s} (Strong) Shifted from Bottom: Bull Run`, `${s} (WTT) Shifted from Bottom: 2× Bull Run`, `${s} (WTB) Shifted from Bottom: Bearish`];
  expect(all("R")).toEqual(["Strong Res: Slightly Bearish", ...same("Res")]);
  expect(all("S")).toEqual(["Strong Sup: Slightly Bullish", ...same("Sup")]);
});
