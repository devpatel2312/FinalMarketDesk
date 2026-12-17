// Candle chart + footprint + liquidity ladder. React only mounts it; all updates flow through a
// requestAnimationFrame loop that reads OrderFlowState version counters (no React render per tick).
import {
  CandlestickSeries, ColorType, createChart, createSeriesMarkers, CrosshairMode, HistogramSeries, LineSeries, type IChartApi, type ISeriesApi, type SeriesMarker, type Time, type UTCTimestamp,
} from "lightweight-charts";
import { Crosshair, Maximize, Maximize2, Minimize2, Minus, Plus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { CandleCard } from "./CandleCard";
import { api, qs } from "../lib/api";
import { usePrefs } from "../lib/store";
import { compactIndian } from "../lib/format";
import { cumulativeDelta, type VpMode, type VpRow } from "./analytics";
import { FootprintPrimitive, LadderPrimitive, ladderWidth, ProfilePrimitive, SrLinesPrimitive, type Colors } from "./primitives";
import { type AlgoSignals, signalMarkers, signalStatus } from "./signals";
import type { SrLine } from "./srLines";
import { compact, pendingCandles, type OrderFlowState } from "./state";
import type { BreakdownRow, OfConfig } from "./types";

const css = (v: string) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

function tzOffsetMs(tz: string, at = Date.now()): number {
  const d = new Date(at);
  return new Date(d.toLocaleString("en-US", { timeZone: tz })).getTime() - new Date(d.toLocaleString("en-US", { timeZone: "UTC" })).getTime();
}

export interface ChartToggles { ladder: boolean; footprint: boolean; highlightStrike: number | null; vp: boolean; zones: boolean; dpoc: boolean; delta: boolean; vpMode: VpMode }

/** Terminal palette (dark): near-black navy, subtle grid. */
const TERMINAL = { bg: "#070b14", grid: "#141b2b", line: "#1e2738" };

const ANIM_FRAME_MS = 50;
const TF_STEP: Record<string, number> = { "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000 };

declare global { interface Window { __of?: { fps: number; frames: number; draws: number; candles: number; cellsMode: boolean } } }

export function OrderFlowChart({ st, cfg, toggles, symbol, mode, expiries, tf, srLines, signals, full, onFull, onPickCandle, onHoverCandle }:
  { st: OrderFlowState; cfg: OfConfig; toggles: ChartToggles; symbol: string; mode: "live" | "replay"; expiries: string[] | null; tf: string; srLines: SrLine[];
    /** null = switched off, undefined = loading */
    signals: AlgoSignals | null | undefined; full: boolean; onFull: () => void;
    onPickCandle?: (t: number | null) => void; onHoverCandle?: (t: number | null) => void }) {
  const el = useRef<HTMLDivElement>(null);
  const tip = useRef<HTMLDivElement>(null);
  const prims = useRef<{ fp: FootprintPrimitive; lad: LadderPrimitive; prof: ProfilePrimitive; sr: SrLinesPrimitive; markers: { setMarkers: (m: SeriesMarker<Time>[]) => void }; time: (ms: number) => Time; chart: IChartApi; setDelta: (on: boolean) => void } | null>(null);
  const tz = usePrefs((p) => p.tz);
  // candle card: follows the bar hovered in the delta pane (mouse) or stays on the tapped one (touch) until closed
  const [card, setCard] = useState<{ t: number; x: number; pinned: boolean } | null>(null);
  const cardRef = useRef(card);
  cardRef.current = card;
  const theme = usePrefs((p) => p.theme);
  const props = useRef({ cfg, symbol, mode, expiries, toggles, onPickCandle, onHoverCandle });
  props.current = { cfg, symbol, mode, expiries, toggles, onPickCandle, onHoverCandle };

  useEffect(() => {
    if (!el.current) return;
    const dark = document.documentElement.classList.contains("dark");
    const colors = (): Colors => ({ ...props.current.cfg.ui.colors, text: css("--text"), muted: css("--muted"),
      line: dark ? TERMINAL.line : css("--line"), bg: dark ? TERMINAL.bg : css("--surface") });
    const ui = () => props.current.cfg.ui;
    const shift = tzOffsetMs(tz);
    const T = (t: number) => ((t + shift) / 1000) as UTCTimestamp;
    const c0 = colors();
    const chart: IChartApi = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: dark ? TERMINAL.bg : "transparent" }, textColor: c0.muted,
        fontFamily: "JetBrains Mono, monospace", fontSize: 13, panes: { separatorColor: c0.line, enableResize: true } },
      grid: { vertLines: { visible: false }, horzLines: { visible: false } },
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { mouseWheel: true, pinch: true, axisPressedMouseMove: true },
      kineticScroll: { touch: true, mouse: false },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: c0.line, scaleMargins: { top: 0.06, bottom: 0.14 } },
      timeScale: { borderColor: c0.line, timeVisible: true, secondsVisible: false, rightOffset: 18, barSpacing: 9, minBarSpacing: 1 },
    });
    // Touch: a vertical swipe zooms on the price scale and scrolls the page anywhere else. The library has one switch for
    // both, so it is set when the finger goes down (capture: before the library sees the touch).
    const box = el.current;
    const onTouch = (e: TouchEvent) => {
      const onScale = e.touches[0].clientX > box.getBoundingClientRect().right - chart.priceScale("right").width();
      chart.applyOptions({ handleScroll: { vertTouchDrag: onScale } });
    };
    box.addEventListener("touchstart", onTouch, { passive: true, capture: true });
    const candleColors = { upColor: c0.bullish, downColor: c0.bearish, wickUpColor: c0.bullish, wickDownColor: c0.bearish, borderVisible: false };
    const hidden = { upColor: "rgba(0,0,0,0)", downColor: "rgba(0,0,0,0)", wickUpColor: "rgba(0,0,0,0)", wickDownColor: "rgba(0,0,0,0)" };
    const series: ISeriesApi<"Candlestick"> = chart.addSeries(CandlestickSeries, { ...candleColors, priceLineVisible: true, lastValueVisible: true });
    const fp = new FootprintPrimitive(st, colors, ui);
    const lad = new LadderPrimitive(st, colors, ui);
    const prof = new ProfilePrimitive(st, colors, ui);
    prof.tzOffsetMs = shift;
    series.attachPrimitive(prof);
    // ---- delta / cumulative delta pane
    let dHist: ISeriesApi<"Histogram"> | null = null, dLine: ISeriesApi<"Line"> | null = null, deltaDirty = true, deltaAt = 0;
    const setDelta = (on: boolean) => {
      if (on && !dHist) {
        dHist = chart.addSeries(HistogramSeries, { priceLineVisible: false, lastValueVisible: false, priceFormat: { type: "volume" } }, 1);
        dLine = chart.addSeries(LineSeries, { color: c0.imbalance_outline, lineWidth: 2, priceLineVisible: false, priceScaleId: "left",
          priceFormat: { type: "volume" } }, 1);
        chart.applyOptions({ leftPriceScale: { visible: false } });
        chart.panes()[1]?.setHeight(Math.max(70, Math.round((el.current?.clientHeight ?? 500) * 0.18)));
        deltaDirty = true;
      } else if (!on && dHist) {
        chart.removeSeries(dHist); chart.removeSeries(dLine!); dHist = dLine = null;
      }
    };
    const pushDelta = () => {
      if (!dHist || !dLine) return;
      const cd = cumulativeDelta(st.candles, shift);
      const h: { time: UTCTimestamp; value: number; color: string }[] = [], l: { time: UTCTimestamp; value: number }[] = [];
      st.candles.forEach((c, i) => {
        if (c.status === "no_orderflow") return;
        const d = c.delta ?? 0;
        h.push({ time: T(c.t), value: d, color: d >= 0 ? `${c0.bullish}cc` : `${c0.bearish}cc` });
        l.push({ time: T(c.t), value: cd[i] });
      });
      dHist.setData(h); dLine.setData(l);
    };
    fp.onCellsMode = (on) => series.applyOptions(on ? hidden : candleColors);   // cells replace the candle body
    series.attachPrimitive(fp);
    const sr = new SrLinesPrimitive(st, colors, ui);
    series.attachPrimitive(sr);
    series.attachPrimitive(lad);
    prims.current = { fp, lad, prof, sr, markers: createSeriesMarkers(series, []), time: T, chart, setDelta };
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
    const vpTip = (r: VpRow, x: number, y: number) => {
      const d = r.bull - r.bear, share = r.total ? (r.bull / r.total) * 100 : 0;
      const line = (label: string, color: string, qty: string, val: number) =>
        `<tr><td style="color:${color}">${label}</td><td><b>${qty}</b></td><td><b>${r.valKnown ? `₹${compactIndian(val)}` : "—"}</b></td></tr>`;
      showTip(x, y, `<div class="of-tip-h">${r.price.toLocaleString("en-IN")} – ${(r.price + (st.bucket ?? 0)).toLocaleString("en-IN")}</div>
        <div class="m">Traded in the visible candles</div>
        <table><tr class="m"><td></td><td>lots × |Δ|</td><td>traded value</td></tr>
        ${line("Total", "inherit", compact(r.total), r.bullVal + r.bearVal)}
        ${line(`Buy ${share.toFixed(0)}%`, c0.bullish, compact(r.bull), r.bullVal)}
        ${line(`Sell ${(100 - share).toFixed(0)}%`, c0.bearish, compact(r.bear), r.bearVal)}
        ${line("Delta", d >= 0 ? c0.bullish : c0.bearish, `${d >= 0 ? "+" : ""}${compact(d)}`, r.bullVal - r.bearVal)}</table>
        ${r.valKnown ? "" : `<div class="m">₹ value was not recorded for some of these candles</div>`}`);
    };
    let vpAt: { x: number; y: number } | null = null;     // pointer while it is on a profile bar (tooltip follows live data)
    const hoverVp = (at: { x: number; y: number } | null): boolean => {
      const r = at ? prof.hit(at.x, at.y) : null;
      const price = r?.price ?? null;
      vpAt = r ? at : null;
      if (price !== prof.hoverPrice) { prof.hoverPrice = price; prof.requestUpdate(); }
      if (!r || !at) return false;
      tipKey = `V${r.price}`;
      vpTip(r, at.x, at.y);
      return true;
    };
    const touch = window.matchMedia("(hover: none)").matches;
    // The candle card belongs to the delta pane (pane 1): hover a bar there, or tap it on a touch screen.
    chart.subscribeClick((p) => {
      if (!p.point) return;
      const inDelta = p.paneIndex === 1;
      if (!inDelta && (lad.hit(p.point.x, p.point.y) !== null || hoverVp({ x: p.point.x, y: p.point.y }))) { if (touch) setCard(null); return; }
      const lg = chart.timeScale().coordinateToLogical(p.point.x);
      const c = lg === null ? undefined : st.candles[Math.round(lg)];
      if (touch) setCard(inDelta && c && c.status !== "no_orderflow" ? { t: c.t, x: p.point.x, pinned: true } : null);
      else props.current.onPickCandle?.(c ? c.t : null);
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
      if (!p.point) { lad.hoverBucket = null; hoverVp(null); hideTip(); hover(null); if (!touch && !cardRef.current?.pinned) setCard(null); return; }
      const { x, y } = p.point;
      if (hoverVp(p.paneIndex ? null : { x, y })) {        // on a profile bar: its totals instead of the candle card
        if (lad.hoverBucket !== null) { lad.hoverBucket = null; lad.requestUpdate(); }
        hover(null);
        if (!cardRef.current?.pinned) setCard(null);
        return;
      }
      if (p.paneIndex === 1) {
        if (lad.hoverBucket !== null) { lad.hoverBucket = null; lad.requestUpdate(); }
        hideTip();
        const lg = chart.timeScale().coordinateToLogical(x);
        const i = lg === null ? -1 : Math.round(lg), c = st.candles[i];
        hover(c && st.profiles.has(c.t) ? c.t : null);
        if (touch) return;
        if (!c || c.status === "no_orderflow") setCard(null);
        else if (cardRef.current?.t !== c.t) setCard({ t: c.t, x: chart.timeScale().logicalToCoordinate(i as never) ?? x, pinned: false });
        return;
      }
      if (!touch && cardRef.current) setCard(null);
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
        showTip(x, y, `<div class="of-tip-h">${h.price.toLocaleString("en-IN")}</div>
          <div><span style="color:${c0.bearish}">Bearish</span> ${compact(c.bear)} <span class="m">(${compact(c.bear_qty)} lots)</span></div>
          <div><span style="color:${c0.bullish}">Bullish</span> ${compact(c.bull)} <span class="m">(${compact(c.bull_qty)} lots)</span></div>
          <div class="m">${c.trades} trades${c.unknown ? ` · ${compact(c.unknown)} split 50/50` : ""}</div>
          ${c.ce || c.pe ? `<div class="m">CE bull ${compact(c.ce?.bull ?? 0)} / bear ${compact(c.ce?.bear ?? 0)} · PE bull ${compact(c.pe?.bull ?? 0)} / bear ${compact(c.pe?.bear ?? 0)}</div>` : ""}
          ${c.top?.length ? `<table>${c.top.map(([k, v]) => `<tr><td>${k.slice(5)}</td><td>${compact(v)}</td></tr>`).join("")}</table>` : ""}
          <div class="m">orders consumed ask ${c.ask_orders} / bid ${c.bid_orders}</div>
               <div class="m">cancelled ${compact(c.cancel_qty)} lots (${compact(c.cancel_dq)} × |Δ|)</div>`);
        return;
      }
      hideTip();
    });

    // ---- render loop
    const seen = { c: -1, l: -1, n: 0, lad: -1, fp: -1, prof: -1, bs: -1, w: -1, ladOn: true };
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
        seen.c = st.candlesV; seen.l = st.lastCandleV; seen.n = st.candles.length; redraw = true;
      } else if (st.lastCandleV !== seen.l) {
        for (const c of pendingCandles(st.candles, seen.n)) series.update(toBar(c));
        seen.l = st.lastCandleV; seen.n = st.candles.length; redraw = true;
      }
      if (st.ladderV !== seen.lad || st.fpV !== seen.fp || st.profileV !== seen.prof) {
        seen.lad = st.ladderV; seen.fp = st.fpV; seen.prof = st.profileV; redraw = true;
      } else if (now - lastAnim >= ANIM_FRAME_MS && st.animating(now)) {
        redraw = true;                                   // flash / fade steps: ~20 fps is smooth enough, far cheaper
      }
      if (redraw) lastAnim = now;
      reserve();
      if (redraw && vpAt && !hoverVp(vpAt)) hideTip();
      if (redraw) { draws++; lad.requestUpdate(); prof.requestUpdate(); deltaDirty = true; }
      if (deltaDirty && dHist && now - deltaAt >= 250) { deltaDirty = false; deltaAt = now; pushDelta(); }
      window.__of = { fps: Math.round(fps), frames, draws, candles: st.candles.length, cellsMode: fp.cellsMode };
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => { box.removeEventListener("touchstart", onTouch, true); cancelAnimationFrame(raf); if (tipTimer) clearTimeout(tipTimer); if (hoverTimer) clearTimeout(hoverTimer); chart.remove(); prims.current = null; };
  }, [st, tz, theme]);

  useEffect(() => {
    const p = prims.current;
    if (!p) return;
    p.lad.visible = toggles.ladder;
    p.fp.visible = toggles.footprint;
    if (!toggles.footprint && p.fp.cellsMode) { p.fp.cellsMode = false; p.fp.onCellsMode?.(false); }
    p.lad.highlightStrike = toggles.highlightStrike;
    p.prof.toggles = { vp: toggles.vp, zones: toggles.zones, dpoc: toggles.dpoc, ladderOn: toggles.ladder, vpMode: toggles.vpMode };
    p.setDelta(toggles.delta);
    p.lad.requestUpdate(); p.prof.requestUpdate();
  }, [toggles.ladder, toggles.footprint, toggles.highlightStrike, toggles.vp, toggles.vpMode, toggles.zones, toggles.dpoc, toggles.delta, st, tz, theme]);

  useEffect(() => {
    const p = prims.current;
    if (!p) return;
    p.sr.lines = srLines;
    p.sr.ladderOn = toggles.ladder;
    p.sr.requestUpdate();
  }, [srLines, toggles.ladder, st, tz, theme]);

  useEffect(() => {
    const p = prims.current, step = TF_STEP[tf];
    if (!p) return;
    p.markers.setMarkers(step ? signalMarkers(signals, (ms) => p.time(ms - (ms % step)), document.documentElement.classList.contains("dark")) : []);        // not on daily candles
  }, [signals, tf, st, tz, theme]);
  const algo = signals === null ? null : signalStatus(signals);

  const zoom = (f: number) => {
    const ts = prims.current?.chart.timeScale();
    if (ts) ts.applyOptions({ barSpacing: Math.max(1, Math.min(240, ts.options().barSpacing * f)) });
  };
  const tool = "grid h-8 w-8 place-items-center rounded-md text-[#9aa4b8] hover:bg-white/10 hover:text-white";

  return (
    <div className="relative h-full w-full">
      <div ref={el} className="absolute inset-0" />
      <div ref={tip} className="of-tip" style={{ display: "none" }} role="tooltip" />
      {card && (card.pinned
        ? <div className="absolute inset-x-2 top-2 z-20 flex justify-center">
            <CandleCard st={st} t={card.t} cfg={cfg} tz={tz} tf={tf} pinned onClose={() => setCard(null)} style={{ width: "min(100%, 440px)" }} />
          </div>
        : <div className="pointer-events-none absolute top-12 z-20"
            style={(el.current?.clientWidth ?? 0) - card.x > 470 ? { left: card.x + 24 } : { left: Math.max(4, card.x - 24 - 440) }}>
            <CandleCard st={st} t={card.t} cfg={cfg} tz={tz} tf={tf} pinned={false} onClose={() => setCard(null)} style={{ width: 440 }} />
          </div>)}
      {algo && (
        <div role="status" className={`pointer-events-none absolute bottom-[82px] left-2 z-10 max-w-[calc(100%-90px)] rounded-md px-2.5 py-1 text-[12.5px] font-bold text-white ${
          algo.tone === "flat" ? "bg-[#334155]/90" : ""}`} style={algo.tone === "flat" ? undefined : { background: algo.tone === "buy" ? "#15803d" : "#dc2626" }}>{algo.text}</div>
      )}
      <div className="absolute bottom-9 left-2 z-10 flex gap-0.5 rounded-lg border border-white/10 bg-[#0b1220]/85 p-0.5 backdrop-blur" role="toolbar" aria-label="Chart controls">
        <button className={tool} aria-label="Zoom in" title="Zoom in (footprint cells from ~44 px per candle)" onClick={() => zoom(1.4)}><Plus className="h-4 w-4" /></button>
        <button className={tool} aria-label="Zoom out" title="Zoom out" onClick={() => zoom(1 / 1.4)}><Minus className="h-4 w-4" /></button>
        <button className={tool} aria-label="Fit all" title="Fit all candles" onClick={() => prims.current?.chart.timeScale().fitContent()}><Maximize className="h-4 w-4" /></button>
        <button className={tool} aria-label="Go to live" title="Jump to the latest candle" onClick={() => prims.current?.chart.timeScale().scrollToRealTime()}><Crosshair className="h-4 w-4" /></button>
        <button className={tool} aria-label={full ? "Close full chart view" : "Full chart view"} title={full ? "Close full view (Esc)" : "Full view"} onClick={onFull}>
          {full ? <Minimize2 className="h-4 w-4" /> : <Maximize2 className="h-4 w-4" />}</button>
      </div>
    </div>
  );
}
