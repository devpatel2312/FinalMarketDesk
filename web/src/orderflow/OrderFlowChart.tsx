// Candle chart + footprint + liquidity ladder. React only mounts it; all updates flow through a
// requestAnimationFrame loop that reads OrderFlowState version counters (no React render per tick).
import {
  CandlestickSeries, ColorType, createChart, CrosshairMode, type IChartApi, type ISeriesApi, type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import { api, qs } from "../lib/api";
import { usePrefs } from "../lib/store";
import { FootprintPrimitive, LadderPrimitive, ladderWidth, type Colors } from "./primitives";
import { compact, type OrderFlowState } from "./state";
import type { BreakdownRow, OfConfig } from "./types";

const css = (v: string) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

function tzOffsetMs(tz: string, at = Date.now()): number {
  const d = new Date(at);
  return new Date(d.toLocaleString("en-US", { timeZone: tz })).getTime() - new Date(d.toLocaleString("en-US", { timeZone: "UTC" })).getTime();
}

export interface ChartToggles { ladder: boolean; footprint: boolean; highlightStrike: number | null }

const ANIM_FRAME_MS = 50;

declare global { interface Window { __of?: { fps: number; frames: number; draws: number; candles: number; cellsMode: boolean } } }

export function OrderFlowChart({ st, cfg, toggles, symbol, mode, expiries, onPickCandle, onHoverCandle }:
  { st: OrderFlowState; cfg: OfConfig; toggles: ChartToggles; symbol: string; mode: "live" | "replay"; expiries: string[] | null;
    onPickCandle?: (t: number | null) => void; onHoverCandle?: (t: number | null) => void }) {
  const el = useRef<HTMLDivElement>(null);
  const tip = useRef<HTMLDivElement>(null);
  const prims = useRef<{ fp: FootprintPrimitive; lad: LadderPrimitive } | null>(null);
  const tz = usePrefs((p) => p.tz);
  const theme = usePrefs((p) => p.theme);
  const props = useRef({ cfg, symbol, mode, expiries, toggles, onPickCandle, onHoverCandle });
  props.current = { cfg, symbol, mode, expiries, toggles, onPickCandle, onHoverCandle };

  useEffect(() => {
    if (!el.current) return;
    const colors = (): Colors => ({ ...props.current.cfg.ui.colors, text: css("--text"), muted: css("--muted"), line: css("--line"), bg: css("--surface") });
    const ui = () => props.current.cfg.ui;
    const shift = tzOffsetMs(tz);
    const T = (t: number) => ((t + shift) / 1000) as UTCTimestamp;
    const c0 = colors();
    const chart: IChartApi = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: c0.muted, fontFamily: "JetBrains Mono, monospace", fontSize: 14 },
      grid: { vertLines: { color: `${c0.line}66` }, horzLines: { color: `${c0.line}66` } },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: c0.line, scaleMargins: { top: 0.06, bottom: 0.14 } },
      timeScale: { borderColor: c0.line, timeVisible: true, secondsVisible: false, rightOffset: 18, barSpacing: 9, minBarSpacing: 1 },
    });
    const candleColors = { upColor: c0.bullish, downColor: c0.bearish, wickUpColor: c0.bullish, wickDownColor: c0.bearish, borderVisible: false };
    const hidden = { upColor: "rgba(0,0,0,0)", downColor: "rgba(0,0,0,0)", wickUpColor: "rgba(0,0,0,0)", wickDownColor: "rgba(0,0,0,0)" };
    const series: ISeriesApi<"Candlestick"> = chart.addSeries(CandlestickSeries, { ...candleColors, priceLineVisible: true, lastValueVisible: true });
    const fp = new FootprintPrimitive(st, colors, ui);
    const lad = new LadderPrimitive(st, colors, ui);
    fp.onCellsMode = (on) => series.applyOptions(on ? hidden : candleColors);   // cells replace the candle body
    series.attachPrimitive(fp);
    series.attachPrimitive(lad);
    prims.current = { fp, lad };
    (window as unknown as { __ofState?: OrderFlowState }).__ofState = st;    // debugging / browser tests

    // ---- tooltip (one DOM node, positioned directly)
    let tipKey = "";
    let tipTimer: ReturnType<typeof setTimeout> | null = null;
    const cache = new Map<string, { at: number; rows: BreakdownRow[] }>();
    const showTip = (x: number, y: number, html: string) => {
      const t = tip.current!;
      t.innerHTML = html;
      t.style.display = "block";
      const w = t.offsetWidth, h = t.offsetHeight, W = el.current!.clientWidth, H = el.current!.clientHeight;
      t.style.left = `${Math.max(4, Math.min(W - w - 4, x - w - 16))}px`;
      t.style.top = `${Math.max(4, Math.min(H - h - 4, y - h / 2))}px`;
    };
    const hideTip = () => { if (tip.current) tip.current.style.display = "none"; tipKey = ""; };
    const ladderTip = (b: number, x: number, y: number) => {
      const r = st.ladder.get(b);
      if (!r) return hideTip();
      const head = `<div class="of-tip-h">${b.toLocaleString("en-IN")} – ${(b + (st.bucket ?? 0)).toLocaleString("en-IN")}</div>
        <div><span style="color:${c0.resistance}">Resistance</span> ${compact(r[1])} <span class="m">(${compact(r[3])} lots, ${r[5]} orders)</span></div>
        <div><span style="color:${c0.support}">Support</span> ${compact(r[2])} <span class="m">(${compact(r[4])} lots, ${r[6]} orders)</span></div>`;
      const key = `${b}|${(props.current.expiries ?? []).join(",")}`;
      const hit = cache.get(key);
      const body = (rows: BreakdownRow[]) => `<table>${rows.slice(0, 10).map((x) => {
        const k = props.current.toggles.highlightStrike;
        const hl = k !== null && x.strike === k ? ' class="hl"' : "";
        return `<tr${hl}><td>${x.expiry.slice(5)}</td><td>${x.strike} ${x.type}</td><td>${x.book}</td>
          <td style="color:${x.side === "RESISTANCE" ? c0.resistance : c0.support}">${compact(x.dq)}</td>
          <td class="m">${compact(x.qty)}${x.lots !== null && x.lots !== x.qty ? ` (${compact(x.lots)} lots)` : ""}${x.orders !== null ? ` · ${x.orders} ord` : ""}</td></tr>`;
      }).join("")}</table>`;
      showTip(x, y, head + (hit ? body(hit.rows) : `<div class="m">loading breakdown…</div>`));
      if (hit && performance.now() - hit.at < 1500) return;
      if (tipTimer) clearTimeout(tipTimer);
      tipTimer = setTimeout(() => {
        const p = props.current;
        api<{ rows: BreakdownRow[] }>(`/api/orderflow/breakdown/${encodeURIComponent(p.symbol)}?${qs({ price: b, mode: p.mode, expiries: p.expiries?.join(",") })}`)
          .then((res) => { cache.set(key, { at: performance.now(), rows: res.rows }); if (tipKey === `L${b}`) showTip(x, y, head + body(res.rows)); })
          .catch(() => undefined);
      }, 120);
    };
    chart.subscribeClick((p) => {                 // click a candle -> its candle profile
      if (!p.point || lad.hit(p.point.x, p.point.y) !== null) return;
      const lg = chart.timeScale().coordinateToLogical(p.point.x);
      const c = lg === null ? undefined : st.candles[Math.round(lg)];
      props.current.onPickCandle?.(c ? c.t : null);
    });
    let hoverT: number | null = null, hoverAt = 0, hoverTimer: ReturnType<typeof setTimeout> | null = null;
    const hover = (t: number | null) => {           // candle under the pointer -> profile panel, <= 5 updates/s
      if (t === hoverT) return;
      hoverT = t;
      const send = () => { hoverAt = performance.now(); hoverTimer = null; props.current.onHoverCandle?.(hoverT); };
      if (hoverTimer) return;
      const wait = 200 - (performance.now() - hoverAt);
      if (wait <= 0) send(); else hoverTimer = setTimeout(send, wait);
    };
    chart.subscribeCrosshairMove((p) => {
      if (!p.point) { lad.hoverBucket = null; hideTip(); hover(null); return; }
      const { x, y } = p.point;
      if (lad.hit(x, y) === null) {
        const lg = chart.timeScale().coordinateToLogical(x);
        const hc = lg === null ? undefined : st.candles[Math.round(lg)];
        hover(hc && st.profiles.has(hc.t) ? hc.t : null);
      }
      const b = lad.hit(x, y);
      if (b !== lad.hoverBucket) { lad.hoverBucket = b; lad.requestUpdate(); }
      if (b !== null) {
        if (tipKey !== `L${b}`) { tipKey = `L${b}`; ladderTip(b, x, y); }
        return;
      }
      const h = fp.hit(x, y);
      if (h) {
        const c = h.cell;
        tipKey = `F${h.candle.t}${h.price}`;
        showTip(x, y, `<div class="of-tip-h">${h.price.toLocaleString("en-IN")} ${h.candle.status === "approx" ? "· approx." : ""}</div>
          ${h.candle.status === "approx" ? `<div class="m">1-second data; several trades in one second are merged</div>` : ""}
          <div><span style="color:${c0.bearish}">Bearish</span> ${compact(c.bear)} <span class="m">(${compact(c.bear_qty)} lots)</span></div>
          <div><span style="color:${c0.bullish}">Bullish</span> ${compact(c.bull)} <span class="m">(${compact(c.bull_qty)} lots)</span></div>
          <div class="m">${c.trades} trades${c.unknown ? ` · ${compact(c.unknown)} split 50/50` : ""}</div>
          ${c.ce || c.pe ? `<div class="m">CE bull ${compact(c.ce?.bull ?? 0)} / bear ${compact(c.ce?.bear ?? 0)} · PE bull ${compact(c.pe?.bull ?? 0)} / bear ${compact(c.pe?.bear ?? 0)}</div>` : ""}
          ${c.top?.length ? `<table>${c.top.map(([k, v]) => `<tr><td>${k.slice(5)}</td><td>${compact(v)}</td></tr>`).join("")}</table>` : ""}
          ${h.candle.status === "approx"
            ? `<div class="m">orders consumed n/a · cancelled n/a (1-second history has no book)</div>`
            : `<div class="m">orders consumed ask ${c.ask_orders} / bid ${c.bid_orders}</div>
               <div class="m">cancelled ${compact(c.cancel_qty)} lots (${compact(c.cancel_dq)} × |Δ|)</div>`}`);
        return;
      }
      hideTip();
    });

    // ---- render loop
    const seen = { c: -1, l: -1, lad: -1, fp: -1, prof: -1, bs: -1, w: -1, ladOn: true };
    const reserve = () => {                    // room for the ladder right of the last candle (only at the live edge)
      const ts = chart.timeScale();
      const bs = ts.options().barSpacing, w = ts.width();
      if (bs === seen.bs && w === seen.w && lad.visible === seen.ladOn) return;
      seen.bs = bs; seen.w = w; seen.ladOn = lad.visible;
      const want = lad.visible ? Math.ceil((ladderWidth(w) + 14) / bs) : 4;
      if (ts.scrollPosition() >= -1 && Math.abs(ts.options().rightOffset - want) >= 1) ts.applyOptions({ rightOffset: want });
    };
    let raf = 0, frames = 0, draws = 0, t0 = performance.now(), fps = 0, lastAnim = 0;
    const toBar = (c: { t: number; o: number; h: number; l: number; c: number }) => ({ time: T(c.t), open: c.o, high: c.h, low: c.l, close: c.c });
    const frame = () => {
      const now = performance.now();
      frames++;
      if (now - t0 >= 1000) { fps = (frames * 1000) / (now - t0); frames = 0; t0 = now; }
      let redraw = false;
      if (st.candlesV !== seen.c) {
        series.setData(st.candles.map(toBar));
        seen.c = st.candlesV; seen.l = st.lastCandleV; redraw = true;
      } else if (st.lastCandleV !== seen.l) {
        const last = st.candles[st.candles.length - 1];
        if (last) series.update(toBar(last));
        seen.l = st.lastCandleV; redraw = true;
      }
      if (st.ladderV !== seen.lad || st.fpV !== seen.fp || st.profileV !== seen.prof) {
        seen.lad = st.ladderV; seen.fp = st.fpV; seen.prof = st.profileV; redraw = true;
      } else if (now - lastAnim >= ANIM_FRAME_MS && st.animating(now)) {
        redraw = true;                                   // flash / fade steps: ~20 fps is smooth enough, far cheaper
      }
      if (redraw) lastAnim = now;
      reserve();
      if (redraw) { draws++; lad.requestUpdate(); }
      window.__of = { fps: Math.round(fps), frames, draws, candles: st.candles.length, cellsMode: fp.cellsMode };
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => { cancelAnimationFrame(raf); if (tipTimer) clearTimeout(tipTimer); if (hoverTimer) clearTimeout(hoverTimer); chart.remove(); prims.current = null; };
  }, [st, tz, theme]);

  useEffect(() => {
    const p = prims.current;
    if (!p) return;
    p.lad.visible = toggles.ladder;
    p.fp.visible = toggles.footprint;
    if (!toggles.footprint && p.fp.cellsMode) { p.fp.cellsMode = false; p.fp.onCellsMode?.(false); }
    p.lad.highlightStrike = toggles.highlightStrike;
    p.lad.requestUpdate();
  }, [toggles.ladder, toggles.footprint, toggles.highlightStrike]);

  return (
    <div className="relative h-full w-full">
      <div ref={el} className="absolute inset-0" />
      <div ref={tip} className="of-tip" style={{ display: "none" }} role="tooltip" />
    </div>
  );
}
