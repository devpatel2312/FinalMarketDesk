// Canvas layers on the candle series (Lightweight Charts v5 series primitives).
//  * FootprintPrimitive: zoomed in -> per candle a two-column cell grid (RED bearish | GREEN bullish) with
//    imbalance outlines, POC and delta/volume under the candle; zoomed out -> a small delta bar.
//    Candles without captured data get a subtle marker; approximate candles are drawn faded.
//  * LadderPrimitive: in the band between the last candle and the price axis, a horizontal bar per
//    price bucket - RED resistance, GREEN support - scaled to the visible max, value inside the bar,
//    a short flash on change and a fade-out when a level disappears.
// Both draw only what is visible, straight from OrderFlowState; no DOM per cell.
import type {
  IPrimitivePaneRenderer, IPrimitivePaneView, ISeriesApi, ISeriesPrimitive, Logical, SeriesAttachedParameter, SeriesType, Time,
} from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";
import { compact, type OrderFlowState } from "./state";
import type { ChartCandle, FpCell, OfConfig } from "./types";

export type Colors = OfConfig["ui"]["colors"] & { text: string; muted: string; line: string; bg: string };

export const FP_MIN_BAR_PX = 44;            // bar spacing needed for the cell grid
/** Ladder band width in px for a pane of width w (the chart keeps this much room right of the last candle). */
export const ladderWidth = (w: number) => Math.round(Math.min(220, Math.max(120, w * 0.14)));

function rgba(hex: string, a: number): string {
  const h = hex.replace("#", "");
  const n = parseInt(h.length === 3 ? h.split("").map((x) => x + x).join("") : h.slice(0, 6), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${Math.max(0, Math.min(1, a))})`;
}

abstract class Layer implements ISeriesPrimitive<Time> {
  protected p: SeriesAttachedParameter<Time, SeriesType> | null = null;
  visible = true;
  private readonly view: IPrimitivePaneView;
  private readonly rend: IPrimitivePaneRenderer;
  constructor(protected st: OrderFlowState, protected colors: () => Colors, protected cfg: () => OfConfig["ui"], z: "normal" | "top") {
    this.rend = { draw: (t: CanvasRenderingTarget2D) => t.useMediaCoordinateSpace(({ context, mediaSize }) => {
      if (this.visible && this.p) this.draw(context, mediaSize.width, mediaSize.height);
    }) };
    this.view = { zOrder: () => z, renderer: () => this.rend };
  }
  attached(p: SeriesAttachedParameter<Time, SeriesType>) { this.p = p; }
  detached() { this.p = null; }
  paneViews() { return [this.view]; }
  requestUpdate() { this.p?.requestUpdate(); }
  protected get series(): ISeriesApi<SeriesType, Time> { return this.p!.series; }
  protected y(price: number): number | null { return this.series.priceToCoordinate(price); }
  protected abstract draw(ctx: CanvasRenderingContext2D, w: number, h: number): void;
}

// ------------------------------------------------------------------------------------ footprint
export interface CellHit { candle: ChartCandle; price: number; cell: FpCell }

export class FootprintPrimitive extends Layer {
  cellsMode = false;
  onCellsMode: ((on: boolean) => void) | null = null;
  constructor(st: OrderFlowState, colors: () => Colors, cfg: () => OfConfig["ui"]) { super(st, colors, cfg, "normal"); }

  private range(): [number, number] | null {
    const r = this.p!.chart.timeScale().getVisibleLogicalRange();
    if (!r || !this.st.candles.length) return null;
    return [Math.max(0, Math.floor(r.from)), Math.min(this.st.candles.length - 1, Math.ceil(r.to))];
  }

  /** Footprint cell under the pointer (tooltip). */
  hit(x: number, y: number): CellHit | null {
    if (!this.p || !this.cellsMode || !this.st.bucket) return null;
    const lg = this.p.chart.timeScale().coordinateToLogical(x);
    if (lg === null) return null;
    const c = this.st.candles[Math.round(lg)];
    const price = this.series.coordinateToPrice(y);
    if (!c?.cells || price === null) return null;
    const b = Math.floor(price / this.st.bucket + 1e-9) * this.st.bucket;
    const key = Object.keys(c.cells).find((k) => Math.abs(parseFloat(k) - b) < 1e-6);
    return key ? { candle: c, price: b, cell: c.cells[key] } : null;
  }

  protected draw(ctx: CanvasRenderingContext2D, _W: number, H: number): void {
    const rg = this.range();
    const bucket = this.st.bucket;
    const ts = this.p!.chart.timeScale();
    const bs = ts.options().barSpacing;
    const col = this.colors();
    const ui = this.cfg();
    const cells = bs >= FP_MIN_BAR_PX && !!bucket;
    if (cells !== this.cellsMode) {
      this.cellsMode = cells;
      const cb = this.onCellsMode;
      if (cb) queueMicrotask(() => cb(cells));
    }
    if (!rg) return;
    const [from, to] = rg;
    let maxCell = 0, maxDelta = 0;
    for (let i = from; i <= to; i++) {
      const c = this.st.candles[i];
      if (!c || c.status === "no_orderflow") continue;
      maxDelta = Math.max(maxDelta, Math.abs(c.delta ?? 0));
      if (cells && c.cells) for (const k in c.cells) { const x = c.cells[k]; maxCell = Math.max(maxCell, x.bear, x.bull); }
    }
    ctx.save();
    ctx.textBaseline = "middle";
    // zoomed out: everything is batched into one path per colour (thousands of candles per frame)
    const marks = new Path2D(), up = new Path2D(), dn = new Path2D(), upA = new Path2D(), dnA = new Path2D();
    const showMarks = bs >= 3;
    const money: [number, number, number][] = [];                 // [x, bull width, bear width]
    const midText: [number, number, number, boolean][] = [];
    const absorb: [number, number][] = [];
    const bw = Math.max(1, bs * 0.6), half = Math.max(1, bs * 0.3);
    for (let i = from; i <= to; i++) {
      const c = this.st.candles[i];
      const x = ts.logicalToCoordinate(i as Logical);
      if (!c || x === null) continue;
      if (c.status === "no_orderflow") {                          // subtle "no order-flow data" marker
        if (showMarks) marks.rect(x - 1, H - 5, 2, 2);
        if (cells) this.miniCandle(ctx, c, x - bs / 2 + 2, col);
        continue;
      }
      if (cells && c.cells) {
        ctx.globalAlpha = c.status === "approx" ? col.approx_opacity : 1;
        this.cellGrid(ctx, c, x, bs, bucket!, maxCell, ui, col, H);
        ctx.globalAlpha = 1;
      } else if (maxDelta > 0 && c.delta) {                      // zoomed out: delta bar under the candle
        const h = Math.max(1, (Math.abs(c.delta) / maxDelta) * 18);
        const path = c.delta >= 0 ? (c.status === "approx" ? upA : up) : (c.status === "approx" ? dnA : dn);
        path.rect(x - half, H - 6 - h, bw, h);
      }
      const prof = this.st.profiles.get(c.t);
      if (prof) {
        const m = prof.TOTAL.money;                              // thin bull-vs-bear money-flow bar (capital deployed)
        const tot = (m.bull_added ?? 0) + (m.bear_added ?? 0);
        if (tot > 0) {
          const g = (bw * (m.bull_added ?? 0)) / tot;
          money.push([x - half, g, bw - g]);
        }
        if (!cells && bs >= 30) {                                // mid zoom: delta + volume as text
          midText.push([x, c.delta ?? 0, c.volume ?? 0, c.status === "approx"]);
        }
        const v = prof.verdict;                                  // "A" tag at the absorbed price bucket
        if (v.label === "ABSORPTION" && v.absorbed_at !== null && v.absorbed_at !== undefined && bucket) {
          const y = this.y(v.absorbed_at + bucket / 2);
          if (y !== null) absorb.push([x + Math.max(3, bs / 2) + 1, y]);
        }
      }
    }
    for (const [x0, g, r] of money) {
      ctx.fillStyle = col.bullish; ctx.fillRect(x0, H - 3, g, 2);
      ctx.fillStyle = col.bearish; ctx.fillRect(x0 + g, H - 3, r, 2);
    }
    if (midText.length) {
      ctx.textAlign = "center";
      ctx.font = `11px "JetBrains Mono", ui-monospace, monospace`;
      for (const [x, d, vol, ap] of midText) {
        ctx.fillStyle = d >= 0 ? col.bullish : col.bearish;
        ctx.fillText(`${d >= 0 ? "+" : ""}${compact(d)}`, x, H - 40);
        ctx.fillStyle = col.muted;
        ctx.fillText(`${ap ? "≈" : ""}${compact(vol)}`, x, H - 30);
      }
    }
    for (const [x, y] of absorb) {
      ctx.fillStyle = "#f59e0b";
      ctx.beginPath(); ctx.roundRect(x, y - 6, 11, 12, 2); ctx.fill();
      ctx.fillStyle = "#111"; ctx.font = `bold 9px "JetBrains Mono", ui-monospace, monospace`; ctx.textAlign = "center";
      ctx.fillText("A", x + 5.5, y + 0.5);
    }
    ctx.fillStyle = rgba(col.no_data_marker, 0.55); ctx.fill(marks);
    ctx.fillStyle = rgba(col.bullish, 0.8); ctx.fill(up);
    ctx.fillStyle = rgba(col.bearish, 0.8); ctx.fill(dn);
    ctx.fillStyle = rgba(col.bullish, 0.8 * col.approx_opacity); ctx.fill(upA);
    ctx.fillStyle = rgba(col.bearish, 0.8 * col.approx_opacity); ctx.fill(dnA);
    ctx.restore();
  }

  private miniCandle(ctx: CanvasRenderingContext2D, c: ChartCandle, left: number, col: Colors): void {
    const yo = this.y(c.o), yc = this.y(c.c), yh = this.y(c.h), yl = this.y(c.l);
    if (yo === null || yc === null || yh === null || yl === null) return;
    const up = c.c >= c.o;
    ctx.fillStyle = up ? col.bullish : col.bearish;
    ctx.fillRect(left + 2, yh, 1, Math.max(1, yl - yh));
    ctx.fillRect(left, Math.min(yo, yc), 5, Math.max(1, Math.abs(yc - yo)));
  }

  private cellGrid(ctx: CanvasRenderingContext2D, c: ChartCandle, x: number, bs: number, bucket: number, maxCell: number,
                   ui: OfConfig["ui"], col: Colors, H: number): void {
    const left = x - bs / 2 + 2, right = x + bs / 2 - 2;
    this.miniCandle(ctx, c, left, col);
    const cx0 = left + 8, mid = (cx0 + right) / 2, cw = mid - cx0 - 1;
    const minText = ui.footprint_min_text_px;
    const fs = Math.max(10, Math.min(14, Math.floor(cw / 4)));
    ctx.font = `${fs}px "JetBrains Mono", ui-monospace, monospace`;
    for (const k in c.cells) {
      const cell = c.cells![k];
      const b = parseFloat(k);
      const yT = this.y(b + bucket), yB = this.y(b);
      if (yT === null || yB === null || yB < 0 || yT > H) continue;
      const h = Math.max(1, yB - yT - 1);
      const ib = maxCell ? cell.bear / maxCell : 0, iu = maxCell ? cell.bull / maxCell : 0;
      ctx.fillStyle = rgba(col.bearish, cell.bear ? 0.15 + 0.7 * ib : 0.05);
      ctx.fillRect(cx0, yT, cw, h);
      ctx.fillStyle = rgba(col.bullish, cell.bull ? 0.15 + 0.7 * iu : 0.05);
      ctx.fillRect(mid + 1, yT, cw, h);
      if (cell.imb) {
        ctx.strokeStyle = col.imbalance_outline;
        ctx.lineWidth = 1.5;
        ctx.strokeRect(cell.imb === "bear" ? cx0 + 0.75 : mid + 1.75, yT + 0.75, cw - 1.5, h - 1.5);
      }
      if (c.poc !== null && c.poc !== undefined && Math.abs(c.poc - b) < 1e-6) {
        ctx.strokeStyle = rgba(col.text, 0.85);
        ctx.lineWidth = 1;
        ctx.strokeRect(cx0 + 0.5, yT + 0.5, right - cx0 - 1, h - 1);
      }
      if (h >= minText && cw >= 22) {
        const fillAlpha = ctx.globalAlpha;
        ctx.globalAlpha = Math.max(fillAlpha, 0.9);              // approx cells: faded fill, readable text
        ctx.fillStyle = col.text;
        ctx.textAlign = "right";
        ctx.fillText(compact(cell.bear), mid - 3, yT + h / 2);
        ctx.textAlign = "left";
        ctx.fillText(compact(cell.bull), mid + 4, yT + h / 2);
        ctx.globalAlpha = fillAlpha;
      }
    }
    if (bs >= 56) {                                              // candle delta + volume under the candle
      ctx.textAlign = "center";
      ctx.font = `12px "JetBrains Mono", ui-monospace, monospace`;
      ctx.fillStyle = (c.delta ?? 0) >= 0 ? col.bullish : col.bearish;
      ctx.fillText(`${(c.delta ?? 0) >= 0 ? "+" : ""}${compact(c.delta ?? 0)}`, x, H - 36);
      ctx.fillStyle = col.muted;
      ctx.fillText(`${c.status === "approx" ? "≈" : ""}${compact(c.volume ?? 0)}`, x, H - 24);
    }
  }
}

// --------------------------------------------------------------------------------------- ladder
export class LadderPrimitive extends Layer {
  highlightStrike: number | null = null;
  hoverBucket: number | null = null;
  x0 = 0;                                   // ladder band (for hit tests)
  x1 = 0;
  constructor(st: OrderFlowState, colors: () => Colors, cfg: () => OfConfig["ui"]) { super(st, colors, cfg, "top"); }

  /** Ladder bucket under the pointer, or null outside the band. */
  hit(x: number, y: number): number | null {
    if (!this.p || !this.visible || x < this.x0 || x > this.x1 || !this.st.bucket) return null;
    const price = this.series.coordinateToPrice(y);
    if (price === null) return null;
    const b = Math.round(Math.floor(price / this.st.bucket + 1e-9) * this.st.bucket * 1e6) / 1e6;
    return this.st.ladder.has(b) ? b : null;
  }

  protected draw(ctx: CanvasRenderingContext2D, W: number, H: number): void {
    const bucket = this.st.bucket;
    if (!bucket) return;
    const x0 = W - ladderWidth(W);
    const x1 = W - 3;
    this.x0 = x0; this.x1 = x1;
    const span = x1 - x0;
    const pTop = this.series.coordinateToPrice(0), pBot = this.series.coordinateToPrice(H);
    if (pTop === null || pBot === null) return;
    const lo = Math.min(pTop, pBot) - bucket, hi = Math.max(pTop, pBot);
    const max = this.st.ladderMax(lo, hi);
    const col = this.colors();
    const ui = this.cfg();
    const now = performance.now();
    ctx.save();
    ctx.fillStyle = rgba(col.bg, 0.88);                           // opaque band: readable over grid and over candles when scrolled back
    ctx.fillRect(x0 - 2, 0, span + 4, H);
    ctx.strokeStyle = rgba(col.line, 0.9);
    ctx.beginPath(); ctx.moveTo(x0 - 2.5, 0); ctx.lineTo(x0 - 2.5, H); ctx.stroke();
    ctx.textBaseline = "middle";
    ctx.font = `12px "JetBrains Mono", ui-monospace, monospace`;
    const solid = { [col.resistance]: rgba(col.resistance, 0.78), [col.support]: rgba(col.support, 0.78) };
    const white = rgba("#ffffff", 0.95);
    const drawRow = (price: number, res: number, sup: number, alpha: number, flash: number) => {
      const yT = this.y(price + bucket), yB = this.y(price);
      if (yT === null || yB === null || yB < -2 || yT > H + 2 || !max) return;
      const h = Math.max(1, yB - yT - 1);
      const both = res > 0 && sup > 0;
      const parts: [number, string, number, number][] = [];   // value, colour, top, height
      if (res > 0) parts.push([res, col.resistance, yT, both ? h / 2 : h]);
      if (sup > 0) parts.push([sup, col.support, both ? yT + h / 2 : yT, both ? h / 2 : h]);
      for (const [v, c, top, hh] of parts) {
        const len = Math.max(1, (v / max) * span);
        ctx.fillStyle = alpha === 1 ? solid[c] : rgba(c, 0.78 * alpha);
        ctx.fillRect(x0, top, len, Math.max(1, hh - (both ? 0.5 : 0)));
        if (flash > 0) {
          ctx.fillStyle = rgba("#ffffff", 0.45 * flash * alpha);
          ctx.fillRect(x0, top, len, hh);
        }
        if (hh >= 9 && len >= 30) {
          const peak = v >= max * 0.9;
          const strong = v >= max * 0.65;
          if (peak && alpha === 1) {
            ctx.fillStyle = "rgba(245, 158, 11, 0.9)";
            ctx.fillRect(x0, top, len, hh);
            ctx.strokeStyle = "#fbbf24";
            ctx.lineWidth = 1.5;
            ctx.strokeRect(x0 + 0.75, top + 0.75, Math.max(0, len - 1.5), Math.max(0, hh - 1.5));
          }
          ctx.fillStyle = peak && alpha === 1 ? "#111827" : alpha === 1 ? white : rgba("#ffffff", 0.95 * alpha);
          ctx.textAlign = "left";
          ctx.font = `${peak || strong ? "bold " : ""}${peak ? 13 : strong ? 12 : 12}px "JetBrains Mono", ui-monospace, monospace`;
          ctx.fillText(compact(v), x0 + 3, top + hh / 2);
          ctx.font = `12px "JetBrains Mono", ui-monospace, monospace`;
        }
      }
      if (this.hoverBucket === price) {
        ctx.strokeStyle = rgba(col.text, 0.9);
        ctx.strokeRect(x0 + 0.5, yT + 0.5, span - 1, h);
      }
    };
    for (const r of this.st.ladder.values()) {
      if (r[0] < lo || r[0] > hi) continue;
      const fa = this.st.flashAt.get(r[0]);
      const flash = fa !== undefined ? Math.max(0, 1 - (now - fa) / ui.ladder_flash_ms) : 0;
      drawRow(r[0], r[1], r[2], 1, flash);
    }
    for (const [p, f] of this.st.fading) {
      const a = 1 - (now - f.at) / ui.ladder_fade_ms;
      if (a > 0 && p >= lo && p <= hi) drawRow(p, f.row[1], f.row[2], a, 0);
    }
    if (this.highlightStrike !== null) {                        // strike opened from the option chain
      const y = this.y(this.highlightStrike);
      if (y !== null) {
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = "#f59e0b";
        ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = "#f59e0b";
        ctx.textAlign = "left";
        ctx.fillText(`K ${this.highlightStrike}`, 6, y - 8);
      }
    }
    ctx.restore();
  }
}
