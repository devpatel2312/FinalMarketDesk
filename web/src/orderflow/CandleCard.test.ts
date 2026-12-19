import { describe, expect, it } from "vitest";
import { cardRows, gainedOi } from "./CandleCard";
import type { CandleProfile, ChartCandle, FpCell } from "./types";

const cell = (bull: number, bear: number, imb: FpCell["imb"] = null): FpCell => ({ bull, bear, bull_qty: 0, bear_qty: 0, trades: 1,
  unknown: 0, ask_orders: 0, bid_orders: 0, cancel_qty: 0, cancel_dq: 0, imb });

describe("cardRows", () => {
  it("lists only traded prices, highest first, and marks the POC", () => {
    const c: ChartCandle = { t: 0, o: 1, h: 1, l: 1, c: 1, status: "captured", poc: 110,
      cells: { 100: cell(1, 2), 105: cell(0, 0), 110: cell(5, 0.001, "bull"), 115: cell(0.004, 0) } };
    expect(cardRows(c)).toEqual([
      { price: 110, sell: 0.001, buy: 5, imb: "bull", poc: true },
      { price: 100, sell: 2, buy: 1, imb: null, poc: false },
    ]);
  });
  it("keeps at most 16 rows centred on the POC", () => {
    const cells: Record<string, FpCell> = {};
    for (let i = 0; i < 40; i++) cells[String(i * 5)] = cell(1, 1);
    const rows = cardRows({ t: 0, o: 1, h: 1, l: 1, c: 1, status: "captured", poc: 50, cells });
    expect(rows).toHaveLength(16);
    expect(rows.some((r) => r.poc)).toBe(true);
  });
});

it("delta weighted OI gained: puts, calls and puts minus calls", () => {
  const p = (pe?: number, ce?: number) => ({ PE: { oi: { change_dw: pe } }, CE: { oi: { change_dw: ce } } }) as unknown as CandleProfile;
  expect(gainedOi(p(5000, 2000))).toEqual({ pe: 5000, ce: 2000, net: 3000 });
  expect(gainedOi(p(-1000, 2000))!.net).toBe(-3000);
  expect([gainedOi(undefined), gainedOi(p())]).toEqual([null, null]);
});
