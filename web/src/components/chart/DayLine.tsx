/** Pop-up with one value over the day: green above zero, red below. The values of the day so far come from `load`; while it is
 *  open the live value is added every minute. Move over the line (or touch it) to read the time and value. */
import { useQuery } from "@tanstack/react-query";
import { BaselineSeries, ColorType, createChart, CrosshairMode, type IChartApi, type ISeriesApi, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useMemo, useRef, useState } from "react";
import { IST_OFFSET_MS } from "../../lib/candles";
import { usePrefs } from "../../lib/store";
import { EmptyState, ErrorState, Sheet, Skeleton } from "../ui";

export type Point = [t: number, v: number];
/** close: end of the session, after which live values are not added */
export interface DayPoints { points: Point[]; close?: number }
const MIN = 60_000;

/** Loaded points, then the values seen while open: one per minute, the newest wins. */
export function withLive(points: Point[], seen: Map<number, Point>, close = Infinity): Point[] {
  const last = points.length ? points[points.length - 1][0] : 0;
  const live = [...seen.values()].filter((p) => p[0] > last && p[0] <= close).sort((a, b) => a[0] - b[0]);
  return live.length ? [...points, ...live] : points;
}

const css = (v: string) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const clock = (t: number) => new Date(t + IST_OFFSET_MS).toISOString().slice(11, 16);

export function DayLine({ title, hint, id, load, live, fmt, refreshMs = false, onClose }:
  { title: string; hint: string; id: unknown[]; load: () => Promise<DayPoints>; live?: { t: number; v: number } | null;
    fmt: (v: number) => string; refreshMs?: number | false; onClose: () => void }) {
  const theme = usePrefs((p) => p.theme);
  const q = useQuery({ queryKey: ["day-line", ...id], queryFn: load, gcTime: 0, retry: false, refetchInterval: refreshMs, refetchOnWindowFocus: false, placeholderData: (prev) => prev });
  const seen = useRef(new Map<number, Point>());
  const key = JSON.stringify(id), lastKey = useRef(key);
  if (lastKey.current !== key) { lastKey.current = key; seen.current = new Map(); }
  if (live && Number.isFinite(live.v)) seen.current.set(Math.floor(live.t / MIN), [live.t, live.v]);
  const points = useMemo(() => withLive(q.data?.points ?? [], seen.current, q.data?.close), [q.data, live?.t, live?.v]);      // eslint-disable-line react-hooks/exhaustive-deps

  const el = useRef<HTMLDivElement>(null), chart = useRef<{ c: IChartApi; s: ISeriesApi<"Baseline"> } | null>(null), fitted = useRef(0);
  const [at, setAt] = useState<Point | null>(null);
  const fmtRef = useRef(fmt); fmtRef.current = fmt;
  const has = points.length > 0;
  useEffect(() => {
    if (!has || !el.current) return;
    const up = css("--up"), down = css("--down"), line = css("--line");
    const c = createChart(el.current, { autoSize: true, layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: css("--muted"), attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: line } }, crosshair: { mode: CrosshairMode.Magnet },
      rightPriceScale: { borderColor: line }, timeScale: { borderColor: line, timeVisible: true, secondsVisible: false },
      localization: { priceFormatter: (v: number) => fmtRef.current(v) } });
    const s = c.addSeries(BaselineSeries, { baseValue: { type: "price", price: 0 }, lineWidth: 2, priceLineVisible: false,
      topLineColor: up, topFillColor1: `${up}40`, topFillColor2: `${up}08`, bottomLineColor: down, bottomFillColor1: `${down}08`, bottomFillColor2: `${down}40` });
    c.subscribeCrosshairMove((p) => {
      const d = p.seriesData.get(s) as { time: number; value: number } | undefined;
      setAt(d ? [d.time * 1000 - IST_OFFSET_MS, d.value] : null);
    });
    chart.current = { c, s }; fitted.current = 0;
    return () => { c.remove(); chart.current = null; };
  }, [has, theme]);
  useEffect(() => {
    const x = chart.current;
    if (!x) return;
    x.s.setData(points.map(([t, v]) => ({ time: Math.floor((t + IST_OFFSET_MS) / 1000) as UTCTimestamp, value: v })));
    if (Math.abs(points.length - fitted.current) > 5) { x.c.timeScale().fitContent(); fitted.current = points.length; }        // keeps the user's own zoom later
  }, [points, has, theme]);

  const now = at ?? points[points.length - 1];
  const lo = has ? points.reduce((a, b) => (b[1] < a[1] ? b : a)) : null, hi = has ? points.reduce((a, b) => (b[1] > a[1] ? b : a)) : null;
  const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "");
  return (
    <Sheet open onClose={onClose} title={title} wide>
      <div className="space-y-3" data-testid="day-line">
        <p className="text-[12.5px] text-muted">{hint}</p>
        {has ? (<>
          <div className="flex flex-wrap items-baseline gap-x-6 gap-y-1">
            <span data-testid="day-line-value"><span className="num mr-2 text-[14px] text-muted">{clock(now[0])}</span><b className={`num text-[24px] ${tone(now[1])}`}>{fmt(now[1])}</b></span>
            <span className="text-[12.5px] text-muted">High <b className={`num ${tone(hi![1])}`}>{fmt(hi![1])}</b> at <span className="num">{clock(hi![0])}</span></span>
            <span className="text-[12.5px] text-muted">Low <b className={`num ${tone(lo![1])}`}>{fmt(lo![1])}</b> at <span className="num">{clock(lo![0])}</span></span>
          </div>
          {q.isLoading && <p role="status" className="text-[12.5px] font-semibold text-accent">Loading the day so far…</p>}
          {q.error && <p role="alert" className="text-[12.5px] text-down">The day so far could not be loaded ({(q.error as Error).message}). <button type="button" className="underline" onClick={() => void q.refetch()}>Try again</button></p>}
          <div ref={el} className="h-[min(420px,50vh)] w-full" role="img" aria-label={`${title}: ${fmt(points[points.length - 1][1])} at ${clock(points[points.length - 1][0])}`} />
        </>) : q.isLoading ? <Skeleton rows={6} /> : q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : <EmptyState title="No values yet" hint="They appear with the first trades of the session." />}
      </div>
    </Sheet>
  );
}
