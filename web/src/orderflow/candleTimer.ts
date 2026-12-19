// The label of the last price on the price scale, with the time left in the running candle under it.
import type { IPrimitivePaneView, ISeriesPrimitive, SeriesAttachedParameter, SeriesType, Time } from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";
import type { OrderFlowState } from "./state";

const STEP: Record<string, number> = { "1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "3h": 180, "4h": 240 };

/** Milliseconds until the candle that started at `t` ends; null for daily and longer candles. Live, the next candle counts from
 *  its start even before its first trade; in the historical view the last candle of the day stays at zero. */
export function timeLeft(t: number, tf: string, now: number, live: boolean): number | null {
  const step = (STEP[tf] ?? 0) * 60_000;
  if (!step) return null;
  const left = t + step - now;
  return left > 0 ? Math.min(left, step) : live ? step - (now % step) : 0;
}

/** 272_000 -> "04:32", 3_725_000 -> "1:02:05"; a started second counts as whole. */
export function clockText(ms: number): string {
  const s = Math.ceil(ms / 1000), two = (n: number) => String(n).padStart(2, "0");
  return s >= 3600 ? `${Math.floor(s / 3600)}:${two(Math.floor((s % 3600) / 60))}:${two(s % 60)}` : `${two(Math.floor(s / 60))}:${two(s % 60)}`;
}

export class CandleTimer implements ISeriesPrimitive<Time> {
  /** "live" = the clock, a time = the moment of the historical view, null = no running candle (market closed) */
  at: "live" | number | null = null;
  tf = "5m";
  private p: SeriesAttachedParameter<Time, SeriesType> | null = null;
  private second = -1;
  private own = false;
  private readonly view: IPrimitivePaneView = { zOrder: () => "top", renderer: () => ({ draw: (t: CanvasRenderingTarget2D) =>
    t.useMediaCoordinateSpace(({ context, mediaSize }) => this.draw(context, mediaSize.width, mediaSize.height)) }) };
  constructor(private st: OrderFlowState, private colors: () => { bullish: string; bearish: string }) {}

  attached(p: SeriesAttachedParameter<Time, SeriesType>) { this.p = p; }
  detached() { this.p = null; }
  priceAxisPaneViews() { return [this.view]; }

  text(): string | null {
    const c = this.st.candles[this.st.candles.length - 1];
    if (!c || this.at === null) return null;
    const live = this.at === "live", left = timeLeft(c.t, this.tf, live ? Date.now() : (this.at as number), live);
    return left === null ? null : clockText(left);
  }

  /** Called on every animation frame: redraws once a second, and hands the label back to the chart when there is no timer. */
  tick(): void {
    const own = this.text() !== null;
    if (own !== this.own) { this.own = own; this.p?.series.applyOptions({ lastValueVisible: !own }); }
    const s = this.at === "live" ? Math.floor(Date.now() / 1000) : -1;
    if (own && s !== this.second) { this.second = s; this.p?.requestUpdate(); }
  }
  requestUpdate() { this.p?.requestUpdate(); }

  private draw(ctx: CanvasRenderingContext2D, W: number, H: number): void {
    const c = this.st.candles[this.st.candles.length - 1], text = this.text();
    if (!this.p || !c || text === null) return;
    const y = this.p.series.priceToCoordinate(c.c);
    if (y === null || y < 0 || y > H) return;
    const col = this.colors(), top = Math.max(0, Math.min(H - 38, y - 10));        // the price stays level with its line
    ctx.save();
    ctx.fillStyle = c.c >= c.o ? col.bullish : col.bearish; ctx.fillRect(0, top, W, 38);
    ctx.fillStyle = "#ffffff"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.font = `bold 13px "JetBrains Mono", ui-monospace, monospace`; ctx.fillText(this.p.series.priceFormatter().format(c.c), W / 2, top + 11);
    ctx.font = `600 13px "JetBrains Mono", ui-monospace, monospace`; ctx.fillText(text, W / 2, top + 28);
    ctx.restore();
  }
}
