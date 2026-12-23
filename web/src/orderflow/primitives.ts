// Canvas layers on the candle series (Lightweight Charts v5 series primitives).
//  * FootprintPrimitive: zoomed in -> per candle a two-column cell grid (RED bearish | GREEN bullish) with
//    imbalance outlines, POC and delta/volume under the candle; zoomed out -> a small delta bar.
//    Candles without captured data get a subtle marker.
//  * LadderPrimitive: in the band between the last candle and the price axis, a horizontal bar per
//    price bucket - RED resistance, GREEN support - scaled to the visible max, value inside the bar,
//    a short flash on change and a fade-out when a level disappears.
// Both draw only what is visible, straight from OrderFlowState; no DOM per cell.
import type {
  IPrimitivePaneRenderer, IPrimitivePaneView, ISeriesApi, ISeriesPrimitive, Logical, SeriesAttachedParameter, SeriesType, Time,
} from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";
import { developingPoc, srZones, volumeProfile, vpSize, type VolumeProfile, type VpMode, type VpRow } from "./analytics";
import { compact, type OrderFlowState } from "./state";
import type { DeltaBox, ExpiryLine, SrLine } from "./srLines";
import type { ChartCandle, FpCell, OfConfig } from "./types";

export type Colors = OfConfig["ui"]["colors"] & { text: string; muted: string; line: string; bg: string };

export const FP_MIN_BAR_PX = 44;
/** Smallest traded value shown in a footprint cell (below this the side counts as "nothing traded"). */
const MIN_TRADED = 0.005;
const traded = (v: number) => v >= MIN_TRADED;
/** Footprint / profile rows never get taller than this: a coarse bucket becomes a compact row at its mid price. */
export const ROW_MAX_PX = 20;
/** Imbalances are only flagged on cells carrying at least this share of the visible max (no amber on dust trades). */
const IMB_MIN_SHARE = 0.15;
function rowBox(yT: number, yB: number): [number, number] {
  const full = Math.max(1, yB - yT - 1);
  if (full <= ROW_MAX_PX) return [yT, full];
  const h = ROW_MAX_PX, mid = (yT + yB) / 2;
  return [mid - h / 2, h];
}            // bar spacing needed for the cell grid
/** Ladder band width in px for a pane of width w (the chart keeps this much room right of the last candle). */
/** Longest volume-profile bar. */
export const vpBarMax = (w: number) => Math.round(Math.max(48, Math.min(150, w * 0.11)));
export const ladderWidth = (w: number) => Math.round(w < 560 ? Math.min(110, Math.max(80, w * 0.22)) : Math.min(220, Math.max(120, w * 0.14)));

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
  constructor(protected st: OrderFlowState, protected colors: () => Colors, protected cfg: () => OfConfig["ui"], z: "bottom" | "normal" | "top") {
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
  drawCells = false;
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
    if (!key || (!traded(c.cells[key].bear) && !traded(c.cells[key].bull))) return null;
    return { candle: c, price: b, cell: c.cells[key] };
  }

  protected draw(ctx: CanvasRenderingContext2D, _W: number, H: number): void {
    const rg = this.range();
    const bucket = this.st.bucket;
    const ts = this.p!.chart.timeScale();
    const bs = ts.options().barSpacing;
    const col = this.colors();
    const ui = this.cfg();
    // the bid x ask grid is no longer drawn inside the chart: it lives in the candle card (hover / tap)
    const cells = this.drawCells && bs >= FP_MIN_BAR_PX && !!bucket;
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
    const marks = new Path2D(), up = new Path2D(), dn = new Path2D();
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
        if (cells) this.miniCandle(ctx, c, x - 2, 5, col);
        continue;
      }
      if (cells && c.cells) {
        this.cellGrid(ctx, c, x, bs, bucket!, maxCell, ui, col, H);
      } else if (maxDelta > 0 && c.delta) {                      // zoomed out: delta bar under the candle
        const h = Math.max(1, (Math.abs(c.delta) / maxDelta) * 18);
        const path = c.delta >= 0 ? up : dn;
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
    ctx.restore();
  }

  private miniCandle(ctx: CanvasRenderingContext2D, c: ChartCandle, left: number, w: number, col: Colors): void {
    const yo = this.y(c.o), yc = this.y(c.c), yh = this.y(c.h), yl = this.y(c.l);
    if (yo === null || yc === null || yh === null || yl === null) return;
    const up = c.c >= c.o;
    ctx.fillStyle = up ? col.bullish : col.bearish;
    ctx.fillRect(left + Math.floor(w / 2), yh, 1, Math.max(1, yl - yh));
    ctx.fillRect(left, Math.min(yo, yc), w, Math.max(1, Math.abs(yc - yo)));
  }

  /** Bid x Ask footprint: SELL column (crimson) | candle | BUY column (emerald). Bars grow from the candle outwards in
   *  proportion to the visible max; the largest cell of each column is solid, imbalances are amber. */
  private cellGrid(ctx: CanvasRenderingContext2D, c: ChartCandle, x: number, bs: number, bucket: number, maxCell: number,
                   ui: OfConfig["ui"], col: Colors, H: number): void {
    const left = x - bs / 2 + 2, right = x + bs / 2 - 2;
    const cw0 = Math.round(Math.max(5, Math.min(12, bs * 0.1)));            // candle strip in the middle
    const colW = (right - left - cw0 - 4) / 2;
    const sL = left, sR = left + colW;                                     // sell column
    const bL = right - colW;                                               // buy column
    this.miniCandle(ctx, c, x - cw0 / 2, cw0, col);
    const minText = ui.footprint_min_text_px;
    const fs = Math.max(10, Math.min(13, Math.floor(colW / 4.2)));
    ctx.font = `${fs}px "JetBrains Mono", ui-monospace, monospace`;
    let topBear = 0, topBull = 0, sumBear = 0, sumBull = 0, maxCellDelta = 0, yMin = Infinity, yMax = -Infinity, rows = 0;
    for (const k in c.cells) {
      const v = c.cells![k];
      topBear = Math.max(topBear, v.bear); topBull = Math.max(topBull, v.bull);
      sumBear += v.bear; sumBull += v.bull;
      if (traded(v.bear) || traded(v.bull)) rows++;
      if (Math.abs(v.bull - v.bear) > Math.abs(maxCellDelta)) maxCellDelta = v.bull - v.bear;
    }
    const amber = col.imbalance_outline;
    for (const k in c.cells) {
      const cell = c.cells![k];
      if (!traded(cell.bear) && !traded(cell.bull)) continue;            // only prices that actually traded
      const b = parseFloat(k);
      const yT = this.y(b + bucket), yB = this.y(b);
      if (yT === null || yB === null || yB < 0 || yT > H) continue;
      const [y0, h] = rowBox(yT, yB);
      yMin = Math.min(yMin, y0); yMax = Math.max(yMax, y0 + h);
      const rb = maxCell ? cell.bear / maxCell : 0, ru = maxCell ? cell.bull / maxCell : 0;
      const hotBear = traded(cell.bear) && cell.bear === topBear, hotBull = traded(cell.bull) && cell.bull === topBull;
      const imbBear = cell.imb === "bear" && rb >= IMB_MIN_SHARE, imbBull = cell.imb === "bull" && ru >= IMB_MIN_SHARE;
      ctx.fillStyle = rgba(col.text, 0.04); ctx.fillRect(sL, y0, colW, h); ctx.fillRect(bL, y0, colW, h);
      if (traded(cell.bear)) {
        const w = Math.max(2, colW * rb);
        ctx.fillStyle = rgba(col.bearish, hotBear ? 0.9 : 0.25 + 0.4 * rb);
        ctx.fillRect(sR - w, y0, w, h);
      }
      if (traded(cell.bull)) {
        const w = Math.max(2, colW * ru);
        ctx.fillStyle = rgba(col.bullish, hotBull ? 0.9 : 0.25 + 0.4 * ru);
        ctx.fillRect(bL, y0, w, h);
      }
      ctx.lineWidth = 1.5; ctx.strokeStyle = amber;                      // imbalance: thin amber outline only
      if (imbBear) ctx.strokeRect(sL + 0.75, y0 + 0.75, colW - 1.5, h - 1.5);
      if (imbBull) ctx.strokeRect(bL + 0.75, y0 + 0.75, colW - 1.5, h - 1.5);
      if (rows > 1 && c.poc !== null && c.poc !== undefined && Math.abs(c.poc - b) < 1e-6) {   // POC (only meaningful with 2+ rows)
        ctx.strokeStyle = rgba(col.text, 0.8); ctx.lineWidth = 1;
        ctx.strokeRect(sL - 1.5, y0 - 1.5, right - sL + 3, h + 3);
      }
      if (h >= minText && colW >= 22) {
        const fillAlpha = ctx.globalAlpha;
        ctx.globalAlpha = Math.max(fillAlpha, 0.9);              // approx cells: faded fill, readable text
        if (traded(cell.bear)) {                                  // a side that did not trade stays blank
          ctx.fillStyle = imbBear ? amber : col.text;
          ctx.textAlign = "right";
          ctx.fillText(compact(cell.bear), sR - 3, y0 + h / 2);
        }
        if (traded(cell.bull)) {
          ctx.fillStyle = imbBull ? amber : col.text;
          ctx.textAlign = "left";
          ctx.fillText(compact(cell.bull), bL + 3, y0 + h / 2);
        }
        ctx.globalAlpha = fillAlpha;
      }
    }
    if (!Number.isFinite(yMin) || bs < 56) return;
    // fixed footer at the pane bottom: delta over volume, always on the same line for every candle
    const d = c.delta ?? sumBull - sumBear;
    ctx.textAlign = "center";
    ctx.font = `12px "JetBrains Mono", ui-monospace, monospace`;
    ctx.fillStyle = d >= 0 ? col.bullish : col.bearish;
    ctx.fillText(`${d >= 0 ? "+" : ""}${compact(d)}`, x, H - 28);
    ctx.fillStyle = col.muted;
    ctx.fillText(`${compact(c.volume ?? sumBear + sumBull)}`, x, H - 14);
    void maxCellDelta;
  }
}

// ----------------------------------------------------------- volume profile, value area, dPOC, S/R zones
export interface ProfileToggles { vp: boolean; zones: boolean; dpoc: boolean; ladderOn: boolean; vpMode: VpMode }

/** Drawn behind the candles: S/R zones from the resting ladder, the visible-range volume profile on the right (left of
 *  the ladder band) with POC / VAH / VAL lines across the chart, and the developing POC as a step line. */
export class ProfilePrimitive extends Layer {
  toggles: ProfileToggles = { vp: true, zones: true, dpoc: true, ladderOn: true, vpMode: "total" };
  hoverPrice: number | null = null;
  tzOffsetMs = 0;
  private vpKey = "";
  private vp: VolumeProfile | null = null;
  private dpKey = "";
  private dp: (number | null)[] = [];
  constructor(st: OrderFlowState, colors: () => Colors, cfg: () => OfConfig["ui"]) { super(st, colors, cfg, "bottom"); }

  private xRight(W: number) { return W - (this.toggles.ladderOn ? ladderWidth(W) + 8 : 4); }
  private barMax(W: number) { return vpBarMax(W); }
  private maxSize(vp: VolumeProfile) { return vp.rows.reduce((m, r) => Math.max(m, vpSize(r, this.toggles.vpMode)), 0); }

  /** Profile row whose bar is under the pointer (short bars get a minimum width to aim at), or null. */
  hit(x: number, y: number): VpRow | null {
    const bucket = this.st.bucket;
    if (!this.p || !this.visible || !this.toggles.vp || !bucket) return null;
    const W = this.p.chart.timeScale().width(), xr = this.xRight(W);
    if (x > xr || x < xr - this.barMax(W)) return null;
    const vp = this.profile(), price = this.series.coordinateToPrice(y);
    if (!vp || price === null) return null;
    const r = vp.rows.find((q) => price >= q.price && price < q.price + bucket);
    const max = this.maxSize(vp);
    if (!r || !max) return null;
    return x >= xr - Math.max(20, (vpSize(r, this.toggles.vpMode) / max) * this.barMax(W)) ? r : null;
  }

  /** Visible-range profile (cached until the footprint or the range changes). */
  profile(): VolumeProfile | null {
    const r = this.p?.chart.timeScale().getVisibleLogicalRange();
    if (!r) return null;
    const from = Math.max(0, Math.floor(r.from)), to = Math.min(this.st.candles.length - 1, Math.ceil(r.to));
    const key = `${this.st.fpV}|${this.st.candlesV}|${from}|${to}`;
    if (key !== this.vpKey) { this.vpKey = key; this.vp = volumeProfile(this.st.candles, from, to); }
    return this.vp;
  }

  protected draw(ctx: CanvasRenderingContext2D, W: number, H: number): void {
    const bucket = this.st.bucket;
    if (!bucket) return;
    const col = this.colors();
    const tg = this.toggles;
    const xr = this.xRight(W);                // right edge of the drawing area
    ctx.save();
    ctx.textBaseline = "middle";
    ctx.font = `11px "JetBrains Mono", ui-monospace, monospace`;
    if (tg.zones) {
      for (const z of srZones(this.st.ladder.values(), bucket)) {
        const yT = this.y(z.hi), yB = this.y(z.lo);
        if (yT === null || yB === null || yB < 0 || yT > H) continue;
        const c = z.kind === "support" ? col.support : col.resistance;
        ctx.fillStyle = rgba(c, 0.05 - (z.rank - 1) * 0.015); ctx.fillRect(0, yT, xr, Math.max(2, yB - yT));
        ctx.fillStyle = rgba(c, 0.45); ctx.fillRect(0, yT, xr, 1); ctx.fillRect(0, yB - 1, xr, 1);
        ctx.textAlign = "left"; ctx.fillStyle = rgba(c, 0.95);
        ctx.fillText(`${z.kind === "support" ? "S" : "R"}${z.rank} ${compact(z.dq)}`, 6, Math.max(8, Math.min(H - 8, (yT + yB) / 2)));
      }
    }
    if (tg.dpoc && this.st.candles.length) {
      const key = `${this.st.fpV}|${this.st.candlesV}|${this.tzOffsetMs}`;
      if (key !== this.dpKey) { this.dpKey = key; this.dp = developingPoc(this.st.candles, this.tzOffsetMs); }
      const ts = this.p!.chart.timeScale();
      const r = ts.getVisibleLogicalRange();
      if (r) {
        const half = ts.options().barSpacing / 2;
        ctx.strokeStyle = rgba(col.text, 0.45); ctx.lineWidth = 1; ctx.setLineDash([2, 3]);
        ctx.beginPath();
        let open = false;
        for (let i = Math.max(0, Math.floor(r.from)); i <= Math.min(this.dp.length - 1, Math.ceil(r.to)); i++) {
          const v = this.dp[i], x = ts.logicalToCoordinate(i as Logical);
          const y = v === null || x === null ? null : this.y(v + bucket / 2);
          if (y === null || x === null) { open = false; continue; }
          if (!open) { ctx.moveTo(x - half, y); open = true; } else ctx.lineTo(x - half, y);
          ctx.lineTo(x + half, y);
        }
        ctx.stroke(); ctx.setLineDash([]);
      }
    }
    const vp = tg.vp ? this.profile() : null;
    if (vp && vp.max > 0 && vp.poc !== null) {
      const vpW = this.barMax(W), max = this.maxSize(vp) || 1;
      for (const r of vp.rows) {
        const yT0 = this.y(r.price + bucket), yB = this.y(r.price);
        if (yT0 === null || yB === null || yB < 0 || yT0 > H) continue;
        const [yT, h] = rowBox(yT0, yB);
        const w = (vpSize(r, tg.vpMode) / max) * vpW, wb = (r.bull / r.total) * w;
        if (this.hoverPrice === r.price) {
          ctx.strokeStyle = rgba(col.text, 0.9); ctx.lineWidth = 1;
          ctx.strokeRect(xr - w - 1.5, yT - 0.5, w + 2, h + 1);
        }
        if (tg.vpMode === "delta") {                              // one colour: the side that traded more
          const a = r.price >= vp.val! && r.price <= vp.vah! ? 0.7 : 0.35;
          ctx.fillStyle = rgba(r.bull >= r.bear ? col.bullish : col.bearish, a); ctx.fillRect(xr - w, yT, w, h);
        } else if (r.price === vp.poc) {
          ctx.fillStyle = rgba(col.text, 0.75); ctx.fillRect(xr - w, yT, w, h);
        } else {
          const a = r.price >= vp.val! && r.price <= vp.vah! ? 0.5 : 0.22;
          ctx.fillStyle = rgba(col.bullish, a); ctx.fillRect(xr - w, yT, wb, h);
          ctx.fillStyle = rgba(col.bearish, a); ctx.fillRect(xr - w + wb, yT, w - wb, h);
        }
      }
      // no POC / VAH / VAL lines across the chart (histogram only)
    }
    ctx.restore();
  }
}

// --------------------------------------------------------------- option-chain support / resistance lines
/** Colour says what kind of line it is; `text` is readable on `fill`. `line` is for the dark chart, `light` for the light one. */
const LINE: Record<SrLine["tone"], { fill: string; text: string; line: string; light: string; dash: number[]; width: number }> = {
  resistance:     { fill: "#dc2626", text: "#ffffff", line: "#f87171", light: "#dc2626", dash: [], width: 2 },
  support:        { fill: "#15803d", text: "#ffffff", line: "#4ade80", light: "#15803d", dash: [], width: 2 },
  top:            { fill: "#fecaca", text: "#7f1d1d", line: "#fca5a5", light: "#dc2626", dash: [10, 6], width: 1.5 },
  bottom:         { fill: "#bbf7d0", text: "#14532d", line: "#86efac", light: "#15803d", dash: [10, 6], width: 1.5 },
  bookResistance: { fill: "#7c3aed", text: "#ffffff", line: "#a78bfa", light: "#7c3aed", dash: [2, 4], width: 2 },
  bookSupport:    { fill: "#0369a1", text: "#ffffff", line: "#38bdf8", light: "#0369a1", dash: [2, 4], width: 2 },
  weak:           { fill: "#fbbf24", text: "#1a1400", line: "#fbbf24", light: "#b45309", dash: [8, 4], width: 1.5 },
  second:         { fill: "#475569", text: "#ffffff", line: "#94a3b8", light: "#475569", dash: [2, 5], width: 1 },
};
const LABEL_H = 22, WIDE = 900;
/** Width of the label column; on a narrow chart the labels lie over the bars instead of taking room from the candles. */
export const labelColumn = (w: number) => (w >= WIDE ? 260 : 0);
const SHORT: Record<string, string> = { Resistance: "Res", Support: "Sup", "Expected top": "Exp top", "Expected bottom": "Exp bot",
  "Book resistance": "Book R", "Book support": "Book S" };                // narrow charts

/** Heights for labels wanted at `ys` (ascending): at least `gap` apart and within lo..hi, as close to their lines as possible. */
export function placeLabels(ys: number[], gap: number, lo: number, hi: number): number[] {
  const g = ys.length > 1 ? Math.min(gap, (hi - lo) / (ys.length - 1)) : gap;
  const out = ys.map((y) => Math.max(lo, Math.min(hi, y)));
  for (let i = 1; i < out.length; i++) out[i] = Math.max(out[i], out[i - 1] + g);
  if (out.length) out[out.length - 1] = Math.min(out[out.length - 1], hi);
  for (let i = out.length - 2; i >= 0; i--) out[i] = Math.min(out[i], out[i + 1] - g);
  return out;
}

/** Support / resistance lines with one column of labels on the right, in price order. A level outside the visible prices keeps its
 *  label at the top or bottom of the column with an arrow, so it is never silently missing. */
export class SrLinesPrimitive extends Layer {
  lines: SrLine[] = [];
  expiry: ExpiryLine[] = [];                                         // around the last expiry's close: thin, named on the left
  boxes: DeltaBox[] = [];                                            // custom delta 50 %: one pair per day, over that day only
  expirySince: number | null = null;                                 // the last expiry lines start at the first candle after it (ms)
  timeOf: ((ms: number) => Time) | null = null;                      // the chart's time of a moment (ms), set by the chart
  bookOn = true;                                                     // also the ladder's largest levels
  ladderOn = true;
  vpOn = true;
  constructor(st: OrderFlowState, colors: () => Colors, cfg: () => OfConfig["ui"]) { super(st, colors, cfg, "top"); }

  private drawExpiry(ctx: CanvasRenderingContext2D, W: number, H: number): void {
    if (!this.expiry.length) return;
    const dark = document.documentElement.classList.contains("dark"), c = dark ? "#f0abfc" : "#a21caf", wide = W >= WIDE;
    const right = W - (this.ladderOn ? ladderWidth(W) + 4 : 0);
    const x0 = this.expirySince === null ? 0 : Math.max(0, this.xAt(this.expirySince) ?? 0);   // only over the current expiry's days
    ctx.save();
    ctx.font = `600 ${wide ? 12 : 11}px Inter, system-ui, sans-serif`; ctx.textBaseline = "middle"; ctx.textAlign = "left";
    let last = -Infinity;
    for (const l of this.expiry) {                                   // highest price first = top to bottom
      const y = this.y(l.price);
      if (y === null || y < 0 || y > H) continue;
      ctx.strokeStyle = rgba(c, 0.6); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x0, y); ctx.lineTo(right, y); ctx.stroke();
      if (y - last < 17 || y < 44 || y > H - 12) continue;          // no room for its name (zoom in to see it)
      last = y;
      const w = ctx.measureText(l.label).width + 10;
      ctx.fillStyle = dark ? "#1b1026" : "#fdf4ff"; ctx.fillRect(x0 + 4, y - 8, w, 16);
      ctx.fillStyle = c; ctx.fillText(l.label, x0 + 9, y + 0.5);
    }
    ctx.restore();
  }

  all(): SrLine[] { return this.bookOn ? [...this.lines, ...this.st.book.lines] : this.lines; }

  /** x of the first candle at or after ms (before `until`, when given); null: none */
  private xAt(ms: number, until?: number): number | null {
    const c = this.st.candles;
    if (!this.timeOf || !this.p || !c.length) return null;
    let lo = 0, hi = c.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (c[m].t < ms) lo = m + 1; else hi = m; }
    if (lo >= c.length || (until !== undefined && c[lo].t >= until)) return null;
    return this.p.chart.timeScale().timeToCoordinate(this.timeOf(c[lo].t));
  }

  /** Where today's lines begin: the first candle of the last candle's session (09:15 India time). */
  private todayX(): number {
    const c = this.st.candles;
    if (!c.length) return 0;
    const d = new Date(c[c.length - 1].t).toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
    return Math.max(0, this.xAt(Date.parse(`${d}T09:15:00+05:30`)) ?? 0);
  }

  private drawBoxes(ctx: CanvasRenderingContext2D, W: number, H: number): void {
    if (!this.boxes.length) return;
    const right = W - (this.ladderOn ? ladderWidth(W) + 4 : 0);
    ctx.save();
    ctx.font = `600 ${W >= WIDE ? 12 : 11}px Inter, system-ui, sans-serif`; ctx.textBaseline = "top"; ctx.textAlign = "left";
    const COL = { now: "#2563eb", close: "#ea580c", past: "#64748b" } as const;
    let labelY = -Infinity;
    for (const b of this.boxes) {
      const a = this.y(b.hi), z = this.y(b.lo);
      if (a === null || z === null) continue;
      // today's boxes start with the chart's latest session even when it has no candle of today yet (before the open)
      const x0 = this.xAt(b.from, b.to ?? undefined) ?? (b.to === null ? this.todayX() : null);
      if (x0 === null) continue;                                     // that day is not on the chart
      const x1 = Math.min(right, b.to === null ? right : this.xAt(b.to) ?? right);
      if (x1 <= x0) continue;
      const top = Math.min(a, z), h = Math.abs(z - a);
      if (top > H || top + h < 0) continue;
      const c = COL[b.day], solid = b.day === "now";
      ctx.setLineDash(solid ? [] : [6, 4]);
      if (h > 0) { ctx.fillStyle = rgba(c, solid ? 0.12 : 0.06); ctx.fillRect(x0, top, x1 - x0, h); }
      ctx.strokeStyle = rgba(c, solid ? 0.95 : 0.7); ctx.lineWidth = 2;
      for (const y of h > 0 ? [top, top + h] : [top]) { ctx.beginPath(); ctx.moveTo(x0, y); ctx.lineTo(x1, y); ctx.stroke(); }   // top (CE) and bottom (PE)
      ctx.setLineDash([]); ctx.lineWidth = 1;
      if (x1 - x0 > 110) {
        const ly = Math.abs(top - labelY) < 15 ? top + 15 : top;   // two boxes at the same place: labels one under the other
        labelY = ly;
        const parts = [b.pe !== null && `PE ${b.pe}`, b.ce !== null && `CE ${b.ce}`].filter(Boolean).join(" \u2013 ");
        ctx.fillStyle = c; ctx.fillText(`${b.label} \u00b7 ${parts}`, x0 + 4, ly + 3);
      }
    }
    ctx.restore();
  }

  protected draw(ctx: CanvasRenderingContext2D, W: number, H: number): void {
    this.drawBoxes(ctx, W, H);
    this.drawExpiry(ctx, W, H);
    const rows = this.all().map((l) => ({ l, y: this.y(l.price) })).filter((r): r is { l: SrLine; y: number } => r.y !== null).sort((a, b) => a.y - b.y);
    if (!rows.length) return;
    const dark = document.documentElement.classList.contains("dark"), wide = W >= WIDE;
    const right = W - (this.ladderOn ? ladderWidth(W) + 8 : 4) - (wide && this.vpOn ? vpBarMax(W) + 8 : 0);
    const size = wide ? 13 : 11.5, pad = wide ? 8 : 5, gap = wide ? 10 : 6;
    const nameFont = `600 ${size}px Inter, system-ui, sans-serif`, valueFont = `700 ${size}px Inter, system-ui, sans-serif`;
    ctx.save();
    ctx.textBaseline = "middle";
    const width = (font: string, s: string) => { ctx.font = font; return ctx.measureText(s).width; };
    const name = (r: { l: SrLine; y: number }) => `${r.y < 0 ? "\u2191 " : r.y > H ? "\u2193 " : ""}${wide ? r.l.name : SHORT[r.l.name] ?? r.l.name}`;
    const nameW = Math.max(...rows.map((r) => width(nameFont, name(r)))), valueW = Math.max(...rows.map((r) => width(valueFont, r.l.value)));
    const noteW = wide ? Math.max(0, ...rows.map((r) => (r.l.note ? width(nameFont, r.l.note) : 0))) : 0;
    const boxW = pad * 2 + nameW + gap + valueW + (noteW ? gap + noteW : 0), x = right - boxW, stub = wide ? 14 : 8;
    const at = placeLabels(rows.map((r) => r.y), LABEL_H + 3, (wide ? 14 : 48), H - 34);             // clear of the badge and the delta bars
    const from = Math.min(this.todayX(), x - stub);                                                  // the levels are today's: over today only
    rows.forEach((r, i) => {
      const s = LINE[r.l.tone];
      ctx.strokeStyle = dark ? s.line : s.light; ctx.lineWidth = s.width;
      if (r.y >= 0 && r.y <= H) {
        ctx.setLineDash(s.dash);
        ctx.beginPath(); ctx.moveTo(from, r.y); ctx.lineTo(x - stub, r.y); ctx.stroke();
        ctx.setLineDash([]); ctx.lineWidth = 1.5;                                                    // from the line to its label
        ctx.beginPath(); ctx.moveTo(x - stub, r.y); ctx.lineTo(x, at[i]); ctx.stroke();
      }
    });
    rows.forEach((r, i) => {
      const s = LINE[r.l.tone], y = at[i] + 0.5;
      ctx.fillStyle = s.fill;
      ctx.beginPath(); ctx.roundRect(x, at[i] - LABEL_H / 2, boxW, LABEL_H, 4); ctx.fill();
      ctx.fillStyle = s.text;
      ctx.textAlign = "left"; ctx.font = nameFont; ctx.fillText(name(r), x + pad, y);
      ctx.textAlign = "right"; ctx.font = valueFont; ctx.fillText(r.l.value, x + pad + nameW + gap + valueW, y);
      if (noteW && r.l.note) { ctx.font = nameFont; ctx.fillText(r.l.note, right - pad, y); }
    });
    ctx.restore();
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
            ctx.strokeStyle = "#fbbf24";
            ctx.lineWidth = 1.5;
            ctx.strokeRect(x0 + 0.75, top + 0.75, Math.max(0, len - 1.5), Math.max(0, hh - 1.5));
          }
          ctx.fillStyle = alpha === 1 ? white : rgba("#ffffff", 0.95 * alpha);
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
