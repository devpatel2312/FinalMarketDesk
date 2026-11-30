import { describe, expect, it } from "vitest";
import { visibleColumns } from "../components/chain/ChainTable";
import { allColumns, COL, COLUMNS, colDef, DEFAULT_COLUMNS, discoverColumns, formatValue, GROUPS, migrateColumns } from "../components/chain/columns";
import catalog from "./fields.json";
import { aggregate } from "./totals";
import type { Leg, Row } from "./types";

// Field keys a chain leg carries after app/fields.py mapped a Nubra option + order book message and a
// Binance options ticker + mark + open-interest message (tests/test_fields.py checks the raw -> key side).
const NUBRA_LEG = ["ltp", "iv", "delta", "gamma", "theta", "vega", "volume", "oi", "prev_oi", "lot_size", "chg_feed", "price_pcp",
  "ltq", "bid", "ask", "bq", "aq", "bid_orders", "ask_orders", "total_bid_qty", "total_ask_qty", "ts",
  "chg", "chg_pct", "oi_chg", "oi_chg_pct", "intrinsic", "time_value", "prev_close_px"];
const BINANCE_LEG = ["chg_feed", "chg_pct_feed", "ltp", "ltq", "open", "high", "low", "volume", "turnover", "bid", "ask",
  "open_time", "close_time", "first_trade_id", "trade_count", "exercise_price", "mark_price", "bid_iv", "ask_iv", "iv",
  "delta", "theta", "gamma", "vega", "high_limit", "low_limit", "risk_free_rate", "oi", "oi_usd", "oi_time", "last_trade_id", "bq", "aq"];

const leg = (o: Record<string, unknown>): Leg => ({ id: "X", chg_from_open: null, chg_from_prev: null, prev_close: null, day_open: null, ...o } as unknown as Leg);
const row = (strike: number, ce: Record<string, unknown> | null, pe: Record<string, unknown> | null = null): Row =>
  ({ strike, ce: ce && leg(ce), pe: pe && leg(pe) });

describe("column registry (TASK 5)", () => {
  it("has a column for every catalogue field and every change field, with type and formatter", () => {
    for (const f of catalog.fields) {
      const c = COL[f.key];
      expect(c, f.key).toBeDefined();
      expect(["price", "quantity", "percent", "greek", "time"]).toContain(c.kind);
      expect(GROUPS).toContain(c.group);
      expect(typeof formatValue(c, 1234567.891, "indian")).toBe("string");
    }
    for (const b of Object.keys(catalog.changes.baselines)) for (const f of catalog.changes.fields) {
      expect(COL[`${b}_${f}`]).toBeDefined();
      expect(COL[`${b}_${f}_pct`]).toBeDefined();
    }
    expect(new Set(COLUMNS.map((c) => c.group))).toEqual(new Set(GROUPS));
    expect(COLUMNS.length).toBeGreaterThanOrEqual(80);
  });

  it("covers every field of a Nubra and a Binance option leg (none falls back to 'unknown')", () => {
    for (const k of [...NUBRA_LEG, ...BINANCE_LEG]) {
      expect(COL[k], k).toBeDefined();
      expect(colDef(k)!.dynamic).toBeFalsy();
    }
    const rows = [row(25000, Object.fromEntries(NUBRA_LEG.map((k, i) => [k, i + 1])), Object.fromEntries(BINANCE_LEG.map((k, i) => [k, i + 1])))];
    expect(discoverColumns(rows)).toEqual([]);
  });

  it("a new field from the feed appears automatically in 'Other'", () => {
    const rows = [row(25000, { ltp: 1, nubra_new_metric: 5, binance_funding_skew: 0.3 })];
    const found = discoverColumns(rows);
    expect(found.map((c) => c.id)).toEqual(["binance_funding_skew", "nubra_new_metric"]);
    expect(found.every((c) => c.group === "Other" && c.dynamic && c.highlight)).toBe(true);
    expect(found.find((c) => c.id === "nubra_new_metric")!.label).toBe("New Metric (nubra)");
    expect(allColumns(rows).length).toBe(COLUMNS.length + 2);
    expect(colDef("nubra_new_metric")!.get(rows[0].ce, { strike: 25000, side: "ce", row: rows[0], basis: null, analytics: null })).toBe(5);
  });

  it("default is CE OI Chg | CE OI | CE Volume | CE LTP | Strike | PE LTP | PE Volume | PE OI | PE OI Chg", () => {
    expect(DEFAULT_COLUMNS).toEqual(["oi_chg", "oi", "volume", "ltp"]);
    expect([...DEFAULT_COLUMNS].reverse()).toEqual(["ltp", "volume", "oi", "oi_chg"]);       // put side mirrors
  });

  it("migrates the old d_* ids by the baseline setting", () => {
    expect(migrateColumns(["delta", "d_iv", "d_vega", "s_rev"], "open")).toEqual(["delta", "dopen_iv", "dopen_vega"]);
    expect(migrateColumns(["d_oi"], "prev")).toEqual(["dprev_oi"]);
  });

  it("formats with Indian grouping, percent and time", () => {
    expect(formatValue(COL.oi, 12345678, "indian")).toBe("1,23,45,678");
    expect(formatValue(COL.oi, 12345678, "intl")).toBe("12,345,678");
    expect(formatValue(COL.oi_chg, 1500, "indian")).toBe("+1,500");
    expect(formatValue(COL.iv, 15.556, "indian")).toBe("15.56%");
    expect(formatValue(COL.ltp, null, "indian")).toBe("—");
    expect(formatValue(COL.first_trade_id, 1234567, "indian")).toBe("1234567");
    expect(formatValue(COL.ts, Date.UTC(2026, 10, 30, 4, 0, 5), "indian")).toBe("09:30:05");
  });

  it("derived columns", () => {
    const r = row(25000, { bid: 99, ask: 101, ltp: 100, lot_size: 75, oi: 2000 }, { oi: 3000 });
    const ctx = { strike: 25000, side: "ce" as const, row: r, basis: 24500, analytics: null };
    expect(COL.spread.get(r.ce, ctx)).toBe(2);
    expect(COL.spread_pct.get(r.ce, ctx)).toBe(2);
    expect(COL.premium_lot.get(r.ce, ctx)).toBe(7500);
    expect(COL.oi_value.get(r.ce, ctx)).toBe(200000);
    expect(COL.pcr_strike.get(r.ce, ctx)).toBe(1.5);
    expect(COL.moneyness_pct.get(r.ce, ctx)).toBeCloseTo(2.0408, 3);
  });

  it("every numeric column has a footer aggregate and takes part in highlighting", () => {
    for (const c of COLUMNS) {
      if (c.kind === "time") expect(c.agg).toBe("latest");
      else if (c.agg !== null) expect(c.highlight).toBe(true);
    }
    expect(COL.oi.agg).toBe("sum");
    expect(COL.iv.agg).toBe("avg");
    expect(COL.ltp.agg).toBe("avg");
    expect(aggregate([1, 5, 3], "latest")).toBe(5);
  });

  it("column virtualisation renders only the cells near the viewport", () => {
    expect(visibleColumns(4, 4, 0, 1200, 1200)).toEqual({ c0: 0, c1: 4, p0: 0, p1: 4 });     // few columns: all
    const r = visibleColumns(40, 40, 0, 1200, 1200);                                           // 80 cells
    expect(r.c0).toBe(0);
    expect(r.c1).toBeLessThan(20);
    expect(r.p1).toBe(0);                                                                      // puts are off to the right
    const mid = visibleColumns(40, 40, 40 * 122, 1200, 1200);                                  // scrolled to the strike
    expect(mid.c1).toBe(40);
    expect(mid.p0).toBe(0);
    expect(mid.p1).toBeLessThan(15);
  });
});
