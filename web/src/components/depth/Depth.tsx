import { useEffect, useRef } from "react";
import { barWidths, cumulative, heatmapGrid, type Level, scale } from "../../lib/depth";
import { indian } from "../../lib/format";

const fmtP = (p: number, crypto: boolean) => (crypto ? p.toLocaleString("en-US", { maximumFractionDigits: 4 }) : indian(p, 2));
const fmtQ = (q: number, crypto: boolean) => (crypto ? q.toLocaleString("en-US", { maximumFractionDigits: 4 }) : indian(q));

export function Ladder({ bids, asks, crypto, levels }: { bids: Level[]; asks: Level[]; crypto: boolean; levels: number }) {
  const n = Math.max(bids.length, asks.length, 1);
  const w = barWidths(bids, asks);
  const showOrders = !crypto;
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
      <div className="max-h-[min(70vh,1000px)] overflow-y-auto">
        {Array.from({ length: n }, (_, i) => {
          const b = bids[i], a = asks[i];
          return (
            <div key={i} role="row" className="grid grid-cols-2 border-b border-line/60 text-[15px]">
              <div className="relative px-3 py-2">
                {b && <div aria-hidden className="absolute inset-y-0 right-0 bg-up/15" style={{ width: `${w.bids[i] * 100}%` }} />}
                <div className={`num relative grid ${showOrders ? "grid-cols-3" : "grid-cols-2"}`}>
                  {showOrders && <span className="text-muted">{b ? b[2] : ""}</span>}
                  <span className="text-right">{b ? fmtQ(b[1], crypto) : ""}</span>
                  <span className="text-right font-semibold text-up">{b ? fmtP(b[0], crypto) : ""}</span>
                </div>
              </div>
              <div className="relative px-3 py-2">
                {a && <div aria-hidden className="absolute inset-y-0 left-0 bg-down/15" style={{ width: `${w.asks[i] * 100}%` }} />}
                <div className={`num relative grid ${showOrders ? "grid-cols-3" : "grid-cols-2"}`}>
                  <span className="font-semibold text-down">{a ? fmtP(a[0], crypto) : ""}</span>
                  <span className="text-right">{a ? fmtQ(a[1], crypto) : ""}</span>
                  {showOrders && <span className="text-right text-muted">{a ? a[2] : ""}</span>}
                </div>
              </div>
            </div>
          );
        })}
      </div>
      <div className="border-t border-line px-3 py-2 text-[12px] text-muted">
        Showing {levels} levels per side{!crypto && " · 20 levels is the exchange (Nubra) maximum"}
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
  const ref = useCanvas((ctx, w, h) => {
    const c = cumulative(bids, asks);
    if (!c.bids.length && !c.asks.length) return;
    const pad = { l: 8, r: 8, t: 12, b: 26 };
    const prices = [...c.bids.map((x) => x[0]), ...c.asks.map((x) => x[0])];
    const p0 = Math.min(...prices), p1 = Math.max(...prices);
    const qMax = Math.max(1, ...c.bids.map((x) => x[1]), ...c.asks.map((x) => x[1]));
    const X = (p: number) => scale(p, p0, p1, pad.l, w - pad.r);
    const Y = (q: number) => scale(q, 0, qMax, h - pad.b, pad.t);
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
    side(c.bids, cssVar("--up") || "#22C55E");
    side(c.asks, cssVar("--down") || "#EF4444");
    ctx.fillStyle = cssVar("--muted"); ctx.font = "12px JetBrains Mono, monospace";
    ctx.textAlign = "left"; ctx.fillText(fmtP(p0, crypto), pad.l, h - 8);
    ctx.textAlign = "right"; ctx.fillText(fmtP(p1, crypto), w - pad.r, h - 8);
    ctx.textAlign = "center"; ctx.fillText(`cum. qty max ${fmtQ(qMax, crypto)}`, w / 2, h - 8);
  }, [bids, asks]);
  return <canvas ref={ref} className="h-[240px] w-full" role="img" aria-label="Cumulative depth chart" />;
}

export function Heatmap({ snaps, crypto }: { snaps: { ts: number; bids: Level[]; asks: Level[]; ltp?: number | null }[]; crypto: boolean }) {
  const ref = useCanvas((ctx, w, h) => {
    const rows = 60;
    const g = heatmapGrid(snaps, rows);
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
