import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useRef, useState } from "react";
import { barWidths, cumulative, heatmapGrid, type Level, scale } from "../../lib/depth";
import { compactIndian, indian } from "../../lib/format";

const fmtP = (p: number, crypto: boolean) => (crypto ? p.toLocaleString("en-US", { maximumFractionDigits: 4 }) : indian(p, 2));
const fmtQ = (q: number, crypto: boolean) => (crypto ? q.toLocaleString("en-US", { maximumFractionDigits: 4 }) : indian(q));
export const fmtFunds = (v: number, crypto: boolean) => (crypto ? `USDT ${v.toLocaleString("en-US", { maximumFractionDigits: 2 })}` : `₹${indian(v)}`);
export const fmtFundsCompact = (v: number, crypto: boolean) => (crypto
  ? `${Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(v)} USDT`
  : `₹${compactIndian(v)}`);

const LADDER_ROW = 41;

/** Order book ladder. Only the rows in view are drawn, so a full Binance book (thousands of levels per
 *  side) scrolls as smoothly as a 20-level Nubra one. */
export function Ladder({ bids, asks, crypto, levels, recorded }: { bids: Level[]; asks: Level[]; crypto: boolean; levels: number; recorded?: number | null }) {
  const n = Math.max(bids.length, asks.length, 1);
  const w = barWidths(bids, asks, "notional");
  const showOrders = !crypto;
  const scrollRef = useRef<HTMLDivElement>(null);
  const virt = useVirtualizer({ count: n, getScrollElement: () => scrollRef.current, estimateSize: () => LADDER_ROW, overscan: 12 });
  return (
    <div className="panel overflow-hidden" role="table" aria-label="Order book ladder">
      <div className="grid grid-cols-2 border-b border-line bg-raised text-[13px] font-semibold">
        <div className={`grid ${showOrders ? "grid-cols-3" : "grid-cols-2"} px-3 py-2 text-up`}>
          {showOrders && <span>Orders</span>}<span className="text-right">Qty</span><span className="text-right">Bid</span>
        </div>
        <div className={`grid ${showOrders ? "grid-cols-3" : "grid-cols-2"} px-3 py-2 text-down`}>
          <span>Ask</span><span className="text-right">Qty</span>{showOrders && <span className="text-right">Orders</span>}
        </div>
      </div>
      <div ref={scrollRef} className="max-h-[min(70vh,1000px)] overflow-y-auto" data-testid="depth-ladder">
        <div style={{ height: virt.getTotalSize(), position: "relative" }}>
        {virt.getVirtualItems().map((vi) => {
          const i = vi.index;
          const b = bids[i], a = asks[i];
          return (
            <div key={i} role="row" className="absolute inset-x-0 grid grid-cols-2 border-b border-line/60 text-[15px]"
              style={{ top: 0, height: LADDER_ROW, transform: `translateY(${vi.start}px)` }} data-testid="depth-row">
              <div className="relative px-3 py-2">
                {b && <div aria-hidden className="absolute inset-y-0 right-0 bg-up/15" style={{ width: `${w.bids[i] * 100}%` }} />}
                <div className={`num relative grid ${showOrders ? "grid-cols-3" : "grid-cols-2"}`}>
                  {showOrders && <span className="text-muted">{b ? b[2] : ""}</span>}
                  <span className="flex flex-col items-end leading-tight">
                    <span>{b ? fmtQ(b[1], crypto) : ""}</span>
                    {b && <span className="text-[10px] font-medium text-muted" title={`Estimated notional: ${fmtFunds(b[0] * b[1], crypto)}`}>
                      {fmtFundsCompact(b[0] * b[1], crypto)}
                    </span>}
                  </span>
                  <span className="text-right font-semibold text-up">{b ? fmtP(b[0], crypto) : ""}</span>
                </div>
              </div>
              <div className="relative px-3 py-2">
                {a && <div aria-hidden className="absolute inset-y-0 left-0 bg-down/15" style={{ width: `${w.asks[i] * 100}%` }} />}
                <div className={`num relative grid ${showOrders ? "grid-cols-3" : "grid-cols-2"}`}>
                  <span className="font-semibold text-down">{a ? fmtP(a[0], crypto) : ""}</span>
                  <span className="flex flex-col items-end leading-tight">
                    <span>{a ? fmtQ(a[1], crypto) : ""}</span>
                    {a && <span className="text-[10px] font-medium text-muted" title={`Estimated notional: ${fmtFunds(a[0] * a[1], crypto)}`}>
                      {fmtFundsCompact(a[0] * a[1], crypto)}
                    </span>}
                  </span>
                  {showOrders && <span className="text-right text-muted">{a ? a[2] : ""}</span>}
                </div>
              </div>
            </div>
          );
        })}
        </div>
      </div>
      <div className="border-t border-line px-3 py-2 text-[12px] text-muted" data-testid="depth-levels">
        Showing {levels.toLocaleString("en-US")} levels per side ({bids.length.toLocaleString("en-US")} bids, {asks.length.toLocaleString("en-US")} asks)
        {crypto ? " · the full Binance order book" : " · every level Nubra sends for this contract"}
        {recorded ? ` · recorded: top ${recorded.toLocaleString("en-US")}${crypto ? " per side, once per second" : ""}` : ""}
      </div>
    </div>
  );
}

function useCanvas(draw: (ctx: CanvasRenderingContext2D, w: number, h: number) => void, deps: any[]) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const render = () => {
      const dpr = window.devicePixelRatio || 1;
      const w = c.clientWidth, h = c.clientHeight;
      c.width = w * dpr; c.height = h * dpr;
      const ctx = c.getContext("2d")!;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      draw(ctx, w, h);
    };
    render();
    const ro = new ResizeObserver(render);
    ro.observe(c);
    return () => ro.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return ref;
}

const cssVar = (v: string) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

export function DepthArea({ bids, asks, crypto }: { bids: Level[]; asks: Level[]; crypto: boolean }) {
  const [hover, setHover] = useState<{ x: number; y: number; price: number; bidQty: number; askQty: number; bidFunds: number; askFunds: number } | null>(null);
  const pad = { l: 82, r: 18, t: 28, b: 48 };
  const ref = useCanvas((ctx, w, h) => {
    const c = cumulative(bids, asks, "notional");
    if (!c.bids.length && !c.asks.length) return;
    const prices = [...c.bids.map((x) => x[0]), ...c.asks.map((x) => x[0])];
    const p0 = Math.min(...prices), p1 = Math.max(...prices);
    const valueMax = Math.max(1, ...c.bids.map((x) => x[1]), ...c.asks.map((x) => x[1]));
    const X = (p: number) => scale(p, p0, p1, pad.l, w - pad.r);
    const Y = (q: number) => scale(q, 0, valueMax, h - pad.b, pad.t);
    const muted = cssVar("--muted") || "#64748b";
    const line = cssVar("--line") || "#cbd5e1";
    ctx.font = "11px JetBrains Mono, monospace";
    ctx.textBaseline = "middle";
    // Quantity grid and Y-axis labels.
    for (let i = 0; i <= 4; i++) {
      const q = valueMax * i / 4, y = Y(q);
      ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y);
      ctx.strokeStyle = line; ctx.globalAlpha = i === 0 ? 0.75 : 0.45; ctx.lineWidth = 1; ctx.stroke();
      ctx.globalAlpha = 1; ctx.fillStyle = muted; ctx.textAlign = "right";
      ctx.fillText(fmtFundsCompact(q, crypto), pad.l - 9, y);
    }
    // Fewer price labels on narrow screens to prevent overlap.
    const xTickCount = w < 520 ? 2 : 4;
    for (let i = 0; i <= xTickCount; i++) {
      const p = p0 + (p1 - p0) * i / xTickCount, x = X(p);
      ctx.beginPath(); ctx.moveTo(x, pad.t); ctx.lineTo(x, h - pad.b);
      ctx.strokeStyle = line; ctx.globalAlpha = 0.28; ctx.stroke(); ctx.globalAlpha = 1;
      ctx.fillStyle = muted; ctx.textAlign = i === 0 ? "left" : i === xTickCount ? "right" : "center";
      ctx.fillText(fmtP(p, crypto), x, h - pad.b + 15);
    }
    ctx.fillStyle = muted; ctx.textAlign = "left";
    ctx.fillText("Cumulative estimated value", pad.l, 12);
    ctx.textAlign = "right"; ctx.fillText("Price", w - pad.r, h - 9);

    const side = (pts: [number, number][], color: string) => {
      if (!pts.length) return;
      ctx.beginPath();
      ctx.moveTo(X(pts[0][0]), Y(0));
      for (const [p, q] of pts) { ctx.lineTo(X(p), Y(q)); }
      ctx.lineTo(X(pts[pts.length - 1][0]), Y(0));
      ctx.closePath();
      ctx.fillStyle = color + "33"; ctx.fill();
      ctx.beginPath();
      pts.forEach(([p, q], i) => (i ? ctx.lineTo(X(p), Y(q)) : ctx.moveTo(X(p), Y(q))));
      ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.stroke();
    };
    const bidColor = cssVar("--up") || "#22C55E";
    const askColor = cssVar("--down") || "#EF4444";
    side(c.bids, bidColor);
    side(c.asks, askColor);

    const bestBid = bids[0]?.[0], bestAsk = asks[0]?.[0];
    if (bestBid !== undefined && bestAsk !== undefined) {
      const midX = X((bestBid + bestAsk) / 2);
      ctx.save(); ctx.setLineDash([4, 4]); ctx.beginPath(); ctx.moveTo(midX, pad.t); ctx.lineTo(midX, h - pad.b);
      ctx.strokeStyle = muted; ctx.globalAlpha = 0.8; ctx.stroke(); ctx.restore();
      ctx.fillStyle = muted; ctx.textAlign = "center"; ctx.textBaseline = "top";
      ctx.fillText("MID", midX, pad.t + 3);
    }
    if (hover) {
      const x = X(hover.price);
      ctx.save(); ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(x, pad.t); ctx.lineTo(x, h - pad.b);
      ctx.strokeStyle = muted; ctx.globalAlpha = 0.9; ctx.stroke(); ctx.restore();
    }
  }, [bids, asks, crypto, hover]);

  function onPointerMove(e: React.PointerEvent<HTMLCanvasElement>) {
    const canvas = e.currentTarget;
    const rect = canvas.getBoundingClientRect();
    const x = e.clientX - rect.left, y = e.clientY - rect.top;
    const left = pad.l, right = rect.width - pad.r;
    if (x < left || x > right || y < pad.t || y > rect.height - pad.b) { setHover(null); return; }
    const all = [...bids.map(([p]) => p), ...asks.map(([p]) => p)];
    if (!all.length) { setHover(null); return; }
    const lo = Math.min(...all), hi = Math.max(...all);
    const price = scale(x, left, right, lo, hi);
    const bidLevels = bids.filter(([p]) => p >= price);
    const askLevels = asks.filter(([p]) => p <= price);
    const bidQty = bidLevels.reduce((sum, [, q]) => sum + q, 0);
    const askQty = askLevels.reduce((sum, [, q]) => sum + q, 0);
    const bidFunds = bidLevels.reduce((sum, [p, q]) => sum + p * q, 0);
    const askFunds = askLevels.reduce((sum, [p, q]) => sum + p * q, 0);
    setHover({ x, y, price, bidQty, askQty, bidFunds, askFunds });
  }

  const width = ref.current?.clientWidth ?? 700;
  return (
    <div className="relative">
      <div className="mb-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-muted">
        <span className="inline-flex items-center gap-1.5"><i className="h-2.5 w-2.5 rounded-full bg-up" /> Bid value</span>
        <span className="inline-flex items-center gap-1.5"><i className="h-2.5 w-2.5 rounded-full bg-down" /> Ask value</span>
        <span className="ml-auto">Bars and curves use price × quantity</span>
      </div>
      <canvas ref={ref} onPointerMove={onPointerMove} onPointerLeave={() => setHover(null)}
        className="h-[320px] w-full md:h-[420px]" role="img" aria-label="Cumulative bid and ask depth by price" />
      {hover && <div className="pointer-events-none absolute z-10 rounded-lg border border-line bg-surface/95 px-3 py-2 text-[12px] shadow-lg"
        style={{ left: Math.min(width - 180, Math.max(8, hover.x + 12)), top: 24 + Math.max(36, hover.y - 58) }}>
        <div className="num mb-1 font-semibold">Price {fmtP(hover.price, crypto)}</div>
        <div className="num text-up">Bid value {fmtFunds(hover.bidFunds, crypto)}</div>
        <div className="num text-down">Ask value {fmtFunds(hover.askFunds, crypto)}</div>
        <div className="num mt-1 text-muted">Bid qty {fmtQ(hover.bidQty, crypto)} · Ask qty {fmtQ(hover.askQty, crypto)}</div>
      </div>}
    </div>
  );
}

export function Heatmap({ snaps, crypto }: { snaps: { ts: number; bids: Level[]; asks: Level[]; ltp?: number | null }[]; crypto: boolean }) {
  const ref = useCanvas((ctx, w, h) => {
    const rows = 60;
    const g = heatmapGrid(snaps, rows, "notional");
    if (!g.cells.length) return;
    const pad = { l: 4, r: 70, t: 6, b: 20 };
    const cw = (w - pad.l - pad.r) / g.cells.length, rh = (h - pad.t - pad.b) / rows;
    const hi = cssVar("--hi") || "#3B7BFF";
    g.cells.forEach((col, x) => col.forEach((q, y) => {
      if (!q) return;
      ctx.globalAlpha = Math.min(1, 0.08 + (q / g.maxQ) * 0.92);
      ctx.fillStyle = hi;
      ctx.fillRect(pad.l + x * cw, h - pad.b - (y + 1) * rh, Math.ceil(cw), Math.ceil(rh));
    }));
    ctx.globalAlpha = 1;
    // LTP trace
    ctx.beginPath();
    snaps.forEach((s, x) => {
      if (!s.ltp) return;
      const y = scale(s.ltp, g.lo, g.hi, h - pad.b, pad.t);
      x ? ctx.lineTo(pad.l + x * cw, y) : ctx.moveTo(pad.l, y);
    });
    ctx.strokeStyle = "#F59E0B"; ctx.lineWidth = 1.5; ctx.stroke();
    ctx.fillStyle = cssVar("--muted"); ctx.font = "11px JetBrains Mono, monospace"; ctx.textAlign = "left";
    ctx.fillText(fmtP(g.hi, crypto), w - pad.r + 4, pad.t + 10);
    ctx.fillText(fmtP(g.lo, crypto), w - pad.r + 4, h - pad.b);
    ctx.fillText("-10 min", pad.l, h - 5);
    ctx.textAlign = "right"; ctx.fillText("now", w - pad.r, h - 5);
  }, [snaps]);
  return <canvas ref={ref} className="h-[260px] w-full" role="img" aria-label="Depth heatmap, last 10 minutes" />;
}
