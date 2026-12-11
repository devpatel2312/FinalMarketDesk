// Updated by Codex
export type Level = [number, number, number]; // price, qty, orders

export interface DepthStats { bestBid: number | null; bestAsk: number | null; spread: number | null; mid: number | null;
  spreadBps: number | null; bidQty: number; askQty: number; imbalancePct: number;
  bidNotional: number; askNotional: number; notionalImbalancePct: number }

export function depthStats(bids: Level[], asks: Level[]): DepthStats {
  const bb = bids.length ? bids[0][0] : null;
  const ba = asks.length ? asks[0][0] : null;
  const bq = bids.reduce((a, b) => a + b[1], 0);
  const aq = asks.reduce((a, b) => a + b[1], 0);
  const bidNotional = bids.reduce((sum, [p, q]) => sum + p * q, 0);
  const askNotional = asks.reduce((sum, [p, q]) => sum + p * q, 0);
  const spread = bb !== null && ba !== null ? ba - bb : null;
  const mid = spread !== null ? (ba! + bb!) / 2 : null;
  return { bestBid: bb, bestAsk: ba, spread, mid, spreadBps: mid ? (spread! / mid) * 1e4 : null,
    bidQty: bq, askQty: aq, imbalancePct: bq + aq ? ((bq - aq) / (bq + aq)) * 100 : 0,
    bidNotional, askNotional,
    notionalImbalancePct: bidNotional + askNotional ? ((bidNotional - askNotional) / (bidNotional + askNotional)) * 100 : 0 };
}

/** Cumulative curves by quantity or estimated notional (price × quantity). */
export function cumulative(bids: Level[], asks: Level[], basis: "quantity" | "notional" = "quantity"): { bids: [number, number][]; asks: [number, number][] } {
  const amount = (p: number, q: number) => basis === "notional" ? p * q : q;
  let run = 0;
  const b = [...bids].sort((x, y) => y[0] - x[0]).map(([p, q]) => [p, (run += amount(p, q))] as [number, number]);
  run = 0;
  const a = [...asks].sort((x, y) => x[0] - y[0]).map(([p, q]) => [p, (run += amount(p, q))] as [number, number]);
  return { bids: b, asks: a };
}

/** Bar width (0..1) for a ladder row relative to the largest level on either side. */
export function barWidths(bids: Level[], asks: Level[], basis: "quantity" | "notional" = "quantity"): { bids: number[]; asks: number[] } {
  // a loop, not Math.max(...): a full Binance book has thousands of levels; crypto sizes are often < 1
  let m = 0;
  const amount = ([p, q]: Level) => basis === "notional" ? p * q : q;
  for (const x of bids) if (amount(x) > m) m = amount(x);
  for (const x of asks) if (amount(x) > m) m = amount(x);
  if (!m) m = 1;
  return { bids: bids.map((b) => amount(b) / m), asks: asks.map((a) => amount(a) / m) };
}

/** Map a value to canvas pixels. */
export function scale(v: number, d0: number, d1: number, r0: number, r1: number): number {
  if (d1 === d0) return (r0 + r1) / 2;
  return r0 + ((v - d0) / (d1 - d0)) * (r1 - r0);
}

/** Heatmap grid: rows = price buckets, cols = time snapshots, value = qty or notional. */
export function heatmapGrid(snaps: { ts: number; bids: Level[]; asks: Level[] }[], rows: number, basis: "quantity" | "notional" = "quantity") {
  let lo = Infinity, hi = -Infinity, maxQ = 1;
  const amount = (p: number, q: number) => basis === "notional" ? p * q : q;
  for (const s of snaps) for (const [p, q] of [...s.bids, ...s.asks]) { lo = Math.min(lo, p); hi = Math.max(hi, p); maxQ = Math.max(maxQ, amount(p, q)); }
  if (!Number.isFinite(lo)) return { lo: 0, hi: 0, maxQ: 1, cells: [] as number[][] };
  const step = (hi - lo) / rows || 1;
  const cells = snaps.map((s) => {
    const col = new Array(rows).fill(0);
    for (const [p, q] of [...s.bids, ...s.asks]) col[Math.min(rows - 1, Math.floor((p - lo) / step))] += amount(p, q);
    return col;
  });
  maxQ = Math.max(1, ...cells.flat());
  return { lo, hi, maxQ, cells };
}
