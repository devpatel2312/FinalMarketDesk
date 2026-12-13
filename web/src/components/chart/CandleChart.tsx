import {
  CandlestickSeries, ColorType, createChart, CrosshairMode, HistogramSeries, type IChartApi, type ISeriesApi,
  LineSeries, type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { api, qs } from "../../lib/api";
import {
  bollinger, type Candle, ema, fromColumnar, IST_OFFSET_MS, MAX_CANDLES, prepend, rsi, sma, TF_SECONDS, vwap,
} from "../../lib/candles";
import { indian } from "../../lib/format";
import { usePrefs } from "../../lib/store";
import { ErrorState, Skeleton } from "../ui";

/** Candles from Nubra's history API (/api/compare/candles), refreshed every 30 s. */
const load = (instrument: string, tf: string, from: number, to: number) =>
  api<any>(`/api/compare/candles?${qs({ instrument, tf, from, to })}`).then((j) => fromColumnar({ ...j, oi: j.t.map(() => null) }));
const REFRESH_MS = 30_000;

export type Indicator = "sma" | "ema" | "vwap" | "bb" | "rsi";

function tzOffsetMs(tz: string, at = Date.now()): number {
  const d = new Date(at);
  const local = new Date(d.toLocaleString("en-US", { timeZone: tz }));
  const utc = new Date(d.toLocaleString("en-US", { timeZone: "UTC" }));
  return local.getTime() - utc.getTime();
}

const css = (v: string) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

export function CandleChart({ instrument, tf, indicators = [], height = 460, compact = false }:
  { instrument: string; tf: string; indicators?: Indicator[]; height?: number; compact?: boolean }) {
  const el = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const s = useRef<Record<string, ISeriesApi<any>>>({});
  const data = useRef<Candle[]>([]);
  const loadingOlder = useRef(false);
  const [state, setState] = useState<"loading" | "ok" | "error" | "empty">("loading");
  const [err, setErr] = useState<unknown>(null);
  const [legend, setLegend] = useState<Candle | null>(null);
  const [retry, setRetry] = useState(0);
  const { tz, chartPalette, theme } = usePrefs();
  const dayOffset = IST_OFFSET_MS;
  const shift = tzOffsetMs(tz);
  const T = (t: number) => ((t + shift) / 1000) as UTCTimestamp;
  const decimals = 2;

  function paint(all = true) {
    const cs = data.current;
    if (!cs.length || !s.current.c) return;
    const up = css("--up") || "#22C55E", down = css("--down") || "#EF4444";
    const mono = chartPalette === "mono";
    if (all) {
      s.current.c.setData(cs.map((c) => ({ time: T(c.t), open: c.o, high: c.h, low: c.l, close: c.c })));
      s.current.v.setData(cs.map((c) => ({ time: T(c.t), value: c.v ?? 0, color: c.c >= c.o ? `${mono ? "#8A9BB8" : up}66` : `${mono ? "#55657F" : down}66` })));
      const hasOi = cs.some((c) => c.oi);
      if (s.current.oi) s.current.oi.setData(hasOi ? cs.filter((c) => c.oi).map((c) => ({ time: T(c.t), value: c.oi! })) : []);
      const closes = cs.map((c) => c.c);
      const line = (k: string, vals: (number | null)[]) => s.current[k]?.setData(cs.flatMap((c, i) => (vals[i] === null ? [] : [{ time: T(c.t), value: vals[i]! }])));
      if (s.current.sma) line("sma", sma(closes, 20));
      if (s.current.ema) line("ema", ema(closes, 20));
      if (s.current.vwap) line("vwap", vwap(cs, dayOffset));
      if (s.current.bbu) { const b = bollinger(closes); line("bbu", b.up); line("bbl", b.lo); line("bbm", b.mid); }
      if (s.current.rsi) line("rsi", rsi(closes));
    } else {
      const c = cs[cs.length - 1];
      s.current.c.update({ time: T(c.t), open: c.o, high: c.h, low: c.l, close: c.c });
      s.current.v.update({ time: T(c.t), value: c.v ?? 0, color: c.c >= c.o ? `${up}66` : `${down}66` });
      if (c.oi && s.current.oi) s.current.oi.update({ time: T(c.t), value: c.oi });
    }
  }

  // build chart
  useEffect(() => {
    if (!el.current) return;
    const text = css("--muted"), line = css("--line");
    const chart = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: text, fontFamily: "JetBrains Mono, monospace", fontSize: 12,
        panes: { separatorColor: line, enableResize: true } },
      grid: { vertLines: { color: `${line}80` }, horzLines: { color: `${line}80` } },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: line },
      timeScale: { borderColor: line, timeVisible: true, secondsVisible: TF_SECONDS[tf] < 60 },
      localization: { priceFormatter: (p: number) => indian(p, decimals) },
    });
    chartRef.current = chart;
    const up = css("--up") || "#22C55E", down = css("--down") || "#EF4444";
    const mono = chartPalette === "mono";
    s.current = {};
    s.current.c = chart.addSeries(CandlestickSeries, { upColor: mono ? "#E8EEF8" : up, downColor: mono ? "#55657F" : down,
      borderVisible: false, wickUpColor: mono ? "#E8EEF8" : up, wickDownColor: mono ? "#55657F" : down });
    s.current.v = chart.addSeries(HistogramSeries, { priceFormat: { type: "volume" }, priceLineVisible: false, lastValueVisible: false }, 1);
    if (!compact) s.current.oi = chart.addSeries(LineSeries, { color: "#F59E0B", lineWidth: 2, priceLineVisible: false, title: "OI" }, 2);
    const ov = { lineWidth: 1 as const, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
    if (indicators.includes("sma")) s.current.sma = chart.addSeries(LineSeries, { ...ov, color: "#3B7BFF", title: "SMA20" });
    if (indicators.includes("ema")) s.current.ema = chart.addSeries(LineSeries, { ...ov, color: "#A78BFA", title: "EMA20" });
    if (indicators.includes("vwap")) s.current.vwap = chart.addSeries(LineSeries, { ...ov, color: "#F97316", title: "VWAP" });
    if (indicators.includes("bb")) {
      s.current.bbu = chart.addSeries(LineSeries, { ...ov, color: "#8A9BB8" });
      s.current.bbm = chart.addSeries(LineSeries, { ...ov, color: "#8A9BB880", lineStyle: 2 });
      s.current.bbl = chart.addSeries(LineSeries, { ...ov, color: "#8A9BB8" });
    }
    if (indicators.includes("rsi")) s.current.rsi = chart.addSeries(LineSeries, { color: "#22D3EE", lineWidth: 2, priceLineVisible: false, title: "RSI14" }, compact ? 2 : 3);
    const panes = chart.panes();
    panes[1]?.setHeight(compact ? 60 : 90);
    panes[2]?.setHeight(compact ? 70 : 90);
    panes[3]?.setHeight(90);

    chart.subscribeCrosshairMove((p) => {
      if (!p.time) { setLegend(data.current[data.current.length - 1] ?? null); return; }
      const t = (p.time as number) * 1000 - shift;
      setLegend(data.current.find((c) => c.t === t) ?? null);
    });
    chart.timeScale().subscribeVisibleLogicalRangeChange((r) => {
      if (!r || r.from > 20 || loadingOlder.current || !data.current.length || data.current.length >= MAX_CANDLES) return;
      loadingOlder.current = true;
      const to = data.current[0].t;
      const frm = to - TF_SECONDS[tf] * 1000 * 1500;
      load(instrument, tf, frm, to).then((older) => {
        if (older.length) { data.current = prepend(data.current, older); paint(true); }
      }).finally(() => { loadingOlder.current = false; });
    });
    return () => { chart.remove(); chartRef.current = null; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [instrument, tf, indicators.join(","), chartPalette, theme, tz, compact]);

  // load data
  useEffect(() => {
    let alive = true;
    setState("loading");
    data.current = [];
    const to = Date.now();
    load(instrument, tf, to - TF_SECONDS[tf] * 1000 * 1500, to).then((cs) => {
      if (!alive) return;
      data.current = cs;
      setState(data.current.length ? "ok" : "empty");
      setLegend(data.current[data.current.length - 1] ?? null);
      paint(true);
      chartRef.current?.timeScale().scrollToRealTime();
    }).catch((e) => { if (alive) { setErr(e); setState("error"); } });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [instrument, tf, retry, indicators.join(","), chartPalette, theme, tz, compact]);

  useEffect(() => {                     // refresh the recent candles (no live candle stream)
    const id = setInterval(() => {
      if (!data.current.length) return;
      const last = data.current[data.current.length - 1].t;
      load(instrument, tf, last, Date.now()).then((cs) => {
        if (!cs.length) return;
        data.current = [...data.current.filter((c) => c.t < cs[0].t), ...cs].slice(-MAX_CANDLES);
        paint(true);
        setLegend(data.current[data.current.length - 1]);
      }).catch(() => undefined);
    }, REFRESH_MS);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [instrument, tf]);

  const L = legend;
  const fmt = (v?: number | null) => (v === undefined || v === null ? "—" : indian(v, 2));
  return (
    <div className="relative" style={{ height }}>
      <div className="num pointer-events-none absolute left-2 top-1 z-10 flex flex-wrap gap-x-3 text-[12.5px]">
        <span className="font-semibold text-ink">{instrument} · {tf}</span>
        {L && <>
          <span>O <b>{fmt(L.o)}</b></span><span>H <b>{fmt(L.h)}</b></span><span>L <b>{fmt(L.l)}</b></span>
          <span className={L.c >= L.o ? "text-up" : "text-down"}>C <b>{fmt(L.c)}</b></span>
          <span className="text-muted">V {indian(L.v ?? 0)}</span>{L.oi ? <span className="text-strike">OI {indian(L.oi)}</span> : null}
        </>}
      </div>
      <div ref={el} className="h-full w-full" />
      {state === "loading" && <div className="absolute inset-0 grid place-items-center"><Skeleton className="h-3/4 w-11/12" /></div>}
      {state === "empty" && <div className="absolute inset-0 grid place-items-center text-sm text-muted">No candles from Nubra for this range.</div>}
      {state === "error" && <div className="absolute inset-0 grid place-items-center p-4"><ErrorState error={err} onRetry={() => setRetry((r) => r + 1)} /></div>}
    </div>
  );
}
