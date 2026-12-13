/** Compare chart (TASK 6): up to 6 series - futures (any expiry or continuous), index, stock, option,
 *  fetched on demand (/api/compare/candles: Nubra historical), aligned on one time grid (lib/compare.ts) and drawn with lightweight-charts:
 *  candles (first series) or lines; absolute / % change / rebased to 100; difference A - B (points or %)
 *  or ratio A / B in a pane below with a zero (or 1.0) line. Pan / zoom loads older data lazily, the
 *  crosshair is shared by both panes, the legend shows every value and the difference at the cursor,
 *  and the last candle follows the live feed. Presets are kept in the browser. */
import {
  CandlestickSeries, ColorType, createChart, createSeriesMarkers, CrosshairMode, type IChartApi, type ISeriesApi,
  LineSeries, LineStyle, type SeriesMarker, type Time, type UTCTimestamp,
} from "lightweight-charts";
import { GitCompare, Plus, Save, Search, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { PageTitle, Segmented, Select, Skeleton } from "../components/ui";
import { api, qs } from "../lib/api";
import {
  align, type Bar, baseValue, scaleIds, difference, type DiffUnit, IST_MS, mergeBars, mergeLive, type Norm, normBar, normValue,
  type Overlay, presetRange, RANGE_TF, type RangePreset, ratio, TF_MS, windowFilter,
} from "../lib/compare";
import { indian } from "../lib/format";
import type { Instrument } from "../lib/types";

const COLORS = ["#3B7BFF", "#F59E0B", "#10B981", "#EC4899", "#8B5CF6", "#06B6D4"];
const MAX_SERIES = 6;
const TFS = ["1m", "2m", "3m", "5m", "15m", "30m", "1h", "1d", "1w"];
const LIVE_TFS = new Set(["1m", "3m", "5m", "15m", "30m", "1h", "1d"]);          
const PRESETS: { value: RangePreset; label: string }[] = [
  { value: "today", label: "Today" }, { value: "2d", label: "2D" }, { value: "5d", label: "5D" }, { value: "1w", label: "1W" },
  { value: "1m", label: "1M" }, { value: "3m", label: "3M" }, { value: "custom", label: "Custom" },
];
const STORE = "compare-presets";

type Loaded = { bars: Bar[]; from: number; to: number; moreOlder: boolean; notes: string[]; rolls: { t: number; to: string; offset: number }[];
  error?: string; native?: string; source?: string };
interface State {
  series: string[]; mode: "candles" | "lines"; norm: Norm; overlay: Overlay; unit: DiffUnit; a: number; b: number;
  range: RangePreset; from: string; to: string; tf: string; win: boolean; wFrom: string; wTo: string;
}
interface Preset { name: string; state: State }

const css = (v: string) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const T = (t: number) => ((t + IST_MS) / 1000) as UTCTimestamp;                // the axis shows IST
const fromT = (x: Time) => (x as number) * 1000 - IST_MS;
const toLocal = (ms: number) => new Date(ms + IST_MS).toISOString().slice(0, 16);   // datetime-local (IST)
const fromLocal = (s: string) => Date.parse(`${s}:00Z`) - IST_MS;
const short = (id: string) => id.replace(/^CONT:[A-Z]+:(.+):FUT$/, "$1 FUT (cont.)").replace(/^(NSE|BSE):/, "").replace(/:FUT:(\d{4})-(\d{2})-(\d{2})$/, " FUT $3-$2-$1");
const fmt = (v: number | null | undefined, d = 2) => (v === null || v === undefined || !Number.isFinite(v) ? "--" : indian(v, d));

function readState(p: URLSearchParams): State {
  const range = (p.get("range") as RangePreset) ?? "today";
  const now = Date.now();
  return {
    series: (p.get("s") ?? "").split(",").filter(Boolean).slice(0, MAX_SERIES),
    mode: p.get("mode") === "candles" ? "candles" : "lines", norm: (p.get("norm") as Norm) || "abs",
    overlay: (p.get("ov") as Overlay) || "none", unit: p.get("unit") === "pct" ? "pct" : "pts",
    a: Number(p.get("a") ?? 0), b: Number(p.get("b") ?? 1), range,
    from: p.get("from") ?? toLocal(now - 86_400_000), to: p.get("to") ?? toLocal(now),
    tf: p.get("tf") ?? (range === "custom" ? "5m" : RANGE_TF[range]), win: p.get("win") === "1",
    wFrom: p.get("wf") ?? "09:15", wTo: p.get("wt") ?? "15:30",
  };
}

function writeState(s: State): Record<string, string> {
  return { s: s.series.join(","), mode: s.mode, norm: s.norm, ov: s.overlay, unit: s.unit, a: String(s.a), b: String(s.b),
    range: s.range, tf: s.tf, ...(s.range === "custom" ? { from: s.from, to: s.to } : {}), ...(s.win ? { win: "1", wf: s.wFrom, wt: s.wTo } : {}) };
}

export default function ComparePage() {
  const [params, setParams] = useSearchParams();
  const st = useMemo(() => readState(params), [params]);
  const set = useCallback((p: Partial<State>) => setParams(writeState({ ...readState(params), ...p }), { replace: true }), [params, setParams]);

  // ---------------------------------------------------------------- range
  const [now, setNow] = useState(Date.now());
  const range = useMemo(() => (st.range === "custom" ? { from: fromLocal(st.from), to: fromLocal(st.to) } : presetRange(st.range, now)),
    [st.range, st.from, st.to, now]);
  const live = st.range !== "custom" || range.to > Date.now() - 60_000;

  // ---------------------------------------------------------------- data (on demand, per series)
  const [data, setData] = useState<Record<string, Loaded>>({});
  const [loading, setLoading] = useState(false);
  const key = `${st.series.join(",")}|${st.tf}|${range.from}|${range.to}`;
  useEffect(() => {
    if (!st.series.length) { setData({}); return; }
    let stop = false;
    setLoading(true);
    Promise.all(st.series.map((id) => fetchSeries(id, st.tf, range.from, range.to).then((r) => [id, r] as const)))
      .then((rs) => { if (!stop) setData(Object.fromEntries(rs)); })
      .finally(() => { if (!stop) setLoading(false); });
    return () => { stop = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  const loadingMore = useRef(false);
  const loadOlder = useCallback(async () => {
    const ids = st.series.filter((id) => data[id]?.moreOlder !== false && data[id]?.bars.length);
    if (loadingMore.current || !ids.length) return false;
    loadingMore.current = true;
    try {
      const oldest = Math.min(...ids.map((id) => data[id].from));
      const span = Math.min(range.to - range.from, TF_MS[st.tf] * 1500);
      const got = await Promise.all(ids.map((id) => fetchSeries(id, st.tf, oldest - span, oldest - 1).then((r) => [id, r] as const)));
      let added = false;
      setData((d) => {
        const n = { ...d };
        for (const [id, r] of got) {
          if (!n[id]) continue;
          const merged = mergeBars(n[id].bars, r.bars);
          added ||= merged.length > n[id].bars.length;
          const stopNote = r.error ? [`older data unavailable: ${r.error}`] : r.bars.length ? [] : ["no older data"];
          n[id] = { ...n[id], bars: merged, from: oldest - span, moreOlder: !r.error && r.bars.length > 0,
            notes: [...new Set([...n[id].notes, ...r.notes, ...stopNote])] };
        }
        return n;
      });
      return added;
    } finally { loadingMore.current = false; }
  }, [data, st.series, st.tf, range.from, range.to]);

  const loadNewer = useCallback(async () => {
    if (live || loadingMore.current || !st.series.length) return;
    loadingMore.current = true;
    try {
      const newest = Math.max(...st.series.map((id) => data[id]?.to ?? 0));
      if (newest >= Date.now() - TF_MS[st.tf]) return;
      const span = Math.min(range.to - range.from, TF_MS[st.tf] * 1500);
      const got = await Promise.all(st.series.map((id) => fetchSeries(id, st.tf, newest + 1, newest + span).then((r) => [id, r] as const)));
      setData((d) => {
        const n = { ...d };
        for (const [id, r] of got) if (n[id]) n[id] = { ...n[id], bars: mergeBars(n[id].bars, r.bars), to: newest + span };
        return n;
      });
    } finally { loadingMore.current = false; }
  }, [data, live, st.series, st.tf, range.from, range.to]);

  const onLive = useCallback((id: string, c: Bar) => {
    setData((d) => (d[id] ? { ...d, [id]: { ...d[id], bars: mergeLive(d[id].bars, c) } } : d));
  }, []);

  // ---------------------------------------------------------------- align + normalise
  const aligned = useMemo(() => {
    const a = align(st.series.filter((id) => data[id]).map((id) => ({ id, bars: data[id].bars })));
    return st.win && TF_MS[st.tf] < 86_400_000 ? windowFilter(a, st.wFrom, st.wTo) : a;
  }, [data, st.series, st.win, st.wFrom, st.wTo, st.tf]);

  const A = aligned.series[Math.min(st.a, aligned.series.length - 1)];
  const B = aligned.series[Math.min(st.b, aligned.series.length - 1)];
  const overlayVals = useMemo(() => {
    if (st.overlay === "none" || !A || !B || A === B) return null;
    return st.overlay === "diff" ? difference(A.bars, B.bars, st.unit) : ratio(A.bars, B.bars);
  }, [A, B, st.overlay, st.unit]);

  // ---------------------------------------------------------------- presets
  const [presets, setPresets] = useState<Preset[]>(() => { try { return JSON.parse(localStorage.getItem(STORE) ?? "[]"); } catch { return []; } });
  const savePresets = (p: Preset[]) => { setPresets(p); localStorage.setItem(STORE, JSON.stringify(p)); };
  const [pname, setPname] = useState("");

  const addSeries = (id: string) => { if (!st.series.includes(id) && st.series.length < MAX_SERIES) set({ series: [...st.series, id] }); };
  const removeSeries = (id: string) => {
    const s = st.series.filter((x) => x !== id);
    set({ series: s, a: Math.min(st.a, Math.max(0, s.length - 1)), b: Math.min(st.b, Math.max(0, s.length - 1)) });
  };
  const errors = st.series.map((id) => [id, data[id]?.error] as const).filter(([, e]) => e);
  const notes = [...new Set(st.series.flatMap((id) => (data[id]?.notes ?? []).map((n) => `${short(id)}: ${n}`)))];

  return (
    <div>
      <PageTitle right={<span className="text-[13px] text-muted">On-demand data · not stored</span>}>
        <span className="inline-flex items-center gap-2"><GitCompare className="h-6 w-6" aria-hidden />Compare</span>
      </PageTitle>

      {/* series */}
      <div className="panel mb-3 flex flex-wrap items-center gap-2 p-2.5" data-testid="compare-series">
        {st.series.map((id, i) => (
          <span key={id} className="raised inline-flex items-center gap-2 py-1 pl-2.5 pr-1 text-[13px] font-semibold" data-testid="compare-chip" data-id={id}>
            <span className="h-2.5 w-2.5 rounded-full" style={{ background: COLORS[i] }} aria-hidden />
            {short(id)}
            {i === st.a && st.overlay !== "none" && <b className="rounded bg-raised px-1 text-[10.5px]">A</b>}
            {i === st.b && st.overlay !== "none" && <b className="rounded bg-raised px-1 text-[10.5px]">B</b>}
            <button className="icon-btn h-6 w-6" aria-label={`Remove ${short(id)}`} onClick={() => removeSeries(id)}><X className="h-3.5 w-3.5" /></button>
          </span>
        ))}
        {st.series.length < MAX_SERIES
          ? <SeriesSearch onPick={addSeries} exclude={st.series} />
          : <span className="text-[12.5px] text-muted">Up to {MAX_SERIES} series</span>}
      </div>

      {/* controls */}
      <div className="panel mb-3 flex flex-wrap items-center gap-2 p-2.5 text-[13px]">
        <Segmented label="Chart type" value={st.mode} onChange={(v) => set({ mode: v })}
          options={[{ value: "lines", label: "Lines" }, { value: "candles", label: "Candles" }]} />
        <Select label="Normalisation" value={st.norm} onChange={(v) => set({ norm: v as Norm })}
          options={[{ value: "abs", label: "Absolute" }, { value: "pct", label: "% change from start" }, { value: "rebased", label: "Rebased to 100" }]} />
        <Segmented label="Lower pane" value={st.overlay} onChange={(v) => set({ overlay: v })}
          options={[{ value: "none", label: "No pane" }, { value: "diff", label: "Difference" }, { value: "ratio", label: "Ratio" }]} />
        {st.overlay !== "none" && st.series.length >= 2 && (
          <span className="inline-flex flex-wrap items-center gap-1.5" data-testid="compare-ab">
            <Select label="Series A" value={String(st.a)} onChange={(v) => set({ a: Number(v) })} options={st.series.map((id, i) => ({ value: String(i), label: `A: ${short(id)}` }))} />
            <span className="font-bold text-muted">{st.overlay === "diff" ? "−" : "÷"}</span>
            <Select label="Series B" value={String(st.b)} onChange={(v) => set({ b: Number(v) })} options={st.series.map((id, i) => ({ value: String(i), label: `B: ${short(id)}` }))} />
            {st.overlay === "diff" && <Segmented label="Difference unit" value={st.unit} onChange={(v) => set({ unit: v })}
              options={[{ value: "pts", label: "Points" }, { value: "pct", label: "%" }]} />}
          </span>
        )}
      </div>
      <div className="panel mb-3 flex flex-wrap items-center gap-2 p-2.5 text-[13px]">
        <div className="flex flex-wrap gap-1" role="radiogroup" aria-label="Range" data-testid="compare-range">
          {PRESETS.map((p) => (
            <button key={p.value} role="radio" aria-checked={st.range === p.value} className="chip" aria-pressed={st.range === p.value}
              data-range={p.value}
              onClick={() => { setNow(Date.now()); set({ range: p.value, ...(p.value !== "custom" ? { tf: RANGE_TF[p.value] } : {}) }); }}>{p.label}</button>
          ))}
        </div>
        {st.range === "custom" && (
          <span className="inline-flex flex-wrap items-center gap-1.5">
            <input type="datetime-local" className="field py-1" value={st.from} onChange={(e) => set({ from: e.target.value })} aria-label="From (IST)" />
            <span className="text-muted">to</span>
            <input type="datetime-local" className="field py-1" value={st.to} onChange={(e) => set({ to: e.target.value })} aria-label="To (IST)" />
          </span>
        )}
        <Select label="Timeframe" value={st.tf} onChange={(v) => set({ tf: v })} options={TFS.map((t) => ({ value: t, label: t }))} />
        <label className="inline-flex items-center gap-1.5" title="Only show these hours (IST) for intraday timeframes">
          <input type="checkbox" checked={st.win} onChange={(e) => set({ win: e.target.checked })} className="accent-[var(--accent)]" /> Window
        </label>
        {st.win && (
          <span className="inline-flex items-center gap-1">
            <input type="time" className="field py-1" value={st.wFrom} onChange={(e) => set({ wFrom: e.target.value })} aria-label="Window from" />
            <span className="text-muted">–</span>
            <input type="time" className="field py-1" value={st.wTo} onChange={(e) => set({ wTo: e.target.value })} aria-label="Window to" />
          </span>
        )}
        <span className="ml-auto inline-flex flex-wrap items-center gap-1.5">
          <Select label="Load preset" value="" className="min-w-[150px]" onChange={(v) => { const p = presets.find((x) => x.name === v); if (p) setParams(writeState(p.state), { replace: true }); }}
            options={[{ value: "", label: presets.length ? "Load preset…" : "No presets yet" }, ...presets.map((p) => ({ value: p.name, label: p.name }))]} />
          <input value={pname} onChange={(e) => setPname(e.target.value)} placeholder="Preset name" aria-label="Preset name" className="field w-[140px] py-1" data-testid="compare-preset-name" />
          <button className="btn py-1" disabled={!pname.trim()} data-testid="compare-preset-save"
            onClick={() => { savePresets([...presets.filter((p) => p.name !== pname.trim()), { name: pname.trim(), state: st }]); setPname(""); }}>
            <Save className="h-4 w-4" /> Save
          </button>
          {presets.length > 0 && (
            <button className="icon-btn" aria-label="Delete presets…" title="Delete the preset named in the box"
              onClick={() => savePresets(presets.filter((p) => p.name !== pname.trim()))}><Trash2 className="h-4 w-4" /></button>
          )}
        </span>
      </div>

      {errors.map(([id, e]) => (
        <div key={id} role="alert" className="mb-2 rounded-lg border border-down/40 bg-down/10 px-3 py-2 text-[13px]" data-testid="compare-error">
          <b>{short(id)}:</b> {e}
        </div>
      ))}

      {!st.series.length ? (
        <div className="panel grid place-items-center p-10 text-center text-[14px] text-muted">
          <div><Plus className="mx-auto mb-2 h-6 w-6" />Add series with the search box: a future (any expiry or continuous), an index, a stock or an option.</div>
        </div>
      ) : loading && !Object.keys(data).length ? <Skeleton className="h-[520px]" /> : (
        <CompareChart aligned={aligned} st={st} overlayVals={overlayVals} data={data}
          onNearStart={loadOlder} onNearEnd={loadNewer} />
      )}

      {notes.length > 0 && (
        <ul className="mt-2 space-y-0.5 text-[12px] text-muted" data-testid="compare-notes">{notes.map((n) => <li key={n}>· {n}</li>)}</ul>
      )}
      {live && LIVE_TFS.has(st.tf) && st.series.filter((id) => !id.startsWith("CONT:")).map((id) => (
        <LiveCandle key={`${id}|${st.tf}`} id={id} tf={st.tf} onCandle={onLive} />
      ))}
    </div>
  );
}

async function fetchSeries(id: string, tf: string, from: number, to: number): Promise<Loaded> {
  try {
    const j = await api<any>(`/api/compare/candles?${qs({ instrument: id, tf, from: Math.round(from), to: Math.round(to) })}`);
    const bars: Bar[] = j.t.map((t: number, i: number) => ({ t, o: j.o[i], h: j.h[i], l: j.l[i], c: j.c[i], v: j.v[i] }));
    // older data may exist before any window: keep loading on scroll until a window comes back empty / refused
    return { bars, from: j.from, to: j.to, moreOlder: true, notes: j.notes ?? [], rolls: j.rolls ?? [], native: j.native_tf, source: j.source };
  } catch (e) {
    return { bars: [], from, to, moreOlder: false, notes: [], rolls: [], error: e instanceof Error ? e.message : String(e) };
  }
}

/** Keeps the newest bars current: re-reads the last 30 minutes from Nubra every 30 s (no live candle stream). */
function LiveCandle({ id, tf, onCandle }: { id: string; tf: string; onCandle: (id: string, c: Bar) => void }) {
  useEffect(() => {
    const tick = () => {
      const now = Date.now();
      fetchSeries(id, tf, now - 30 * 60_000, now).then((r) => r.bars.forEach((b) => onCandle(id, b))).catch(() => undefined);
    };
    const t = setInterval(tick, 30_000);
    return () => clearInterval(t);
  }, [id, tf, onCandle]);
  return null;
}

/** Search box: instruments from the master, plus a continuous series for every future underlying found. */
function SeriesSearch({ onPick, exclude }: { onPick: (id: string) => void; exclude: string[] }) {
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<{ id: string; hint: string }[]>([]);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!q.trim()) { setHits([]); return; }
    const t = setTimeout(() => api<Instrument[]>(`/api/search?q=${encodeURIComponent(q)}&limit=30`).then((r) => {
      const ok = r;
      const conts = [...new Set(ok.filter((i) => i.kind === "future").map((i) => `CONT:${i.exchange}:${i.underlying}:FUT`))];
      setHits([...conts.map((id) => ({ id, hint: "future · continuous (rolls at expiry)" })),
        ...ok.map((i) => ({ id: i.instrument_id, hint: `${i.kind}${i.expiry ? ` · ${i.expiry}` : ""}` }))].filter((h) => !exclude.includes(h.id)).slice(0, 25));
    }).catch(() => setHits([])), 150);
    return () => clearTimeout(t);
  }, [q, exclude]);
  return (
    <div className="relative">
      <label className="raised flex items-center gap-2 px-3 py-1.5">
        <Search className="h-4 w-4 text-muted" aria-hidden />
        <input value={q} onChange={(e) => { setQ(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)} onBlur={() => setTimeout(() => setOpen(false), 150)}
          placeholder="Add: NIFTY FUT, NIFTY, RELIANCE, CRUDEOIL…" aria-label="Add series" data-testid="compare-search"
          className="num w-60 bg-transparent text-[14px] outline-none md:w-80" />
      </label>
      {open && hits.length > 0 && (
        <ul className="panel absolute z-30 mt-1 max-h-80 w-[min(92vw,420px)] overflow-y-auto p-1" role="listbox">
          {hits.map((h) => (
            <li key={h.id}>
              <button className="flex w-full justify-between gap-2 rounded-lg px-3 py-2 text-left hover:bg-raised" data-testid="compare-hit" data-id={h.id}
                onMouseDown={() => { onPick(h.id); setQ(""); setOpen(false); }}>
                <span className="num truncate text-[13px]">{h.id}</span><span className="shrink-0 text-[11px] text-muted">{h.hint}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ the chart
function CompareChart({ aligned, st, overlayVals, data, onNearStart, onNearEnd }: {
  aligned: ReturnType<typeof align>; st: State; overlayVals: (number | null)[] | null; data: Record<string, Loaded>;
  onNearStart: () => Promise<boolean>; onNearEnd: () => void;
}) {
  const el = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const series = useRef<ISeriesApi<any>[]>([]);
  const lower = useRef<ISeriesApi<any> | null>(null);
  const [cursor, setCursor] = useState<number | null>(null);
  const grid = useRef(aligned);
  grid.current = aligned;
  const cb = useRef({ onNearStart, onNearEnd });
  cb.current = { onNearStart, onNearEnd };
  const structure = `${aligned.series.map((s) => s.id).join(",")}|${st.mode}|${st.norm}|${st.overlay}|${st.unit}|${st.a}|${st.b}`;

  // build (or rebuild when the structure changes)
  useEffect(() => {
    if (!el.current) return;
    const text = css("--muted"), line = css("--line");
    const c = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: text, fontFamily: "JetBrains Mono, monospace", fontSize: 12,
        panes: { separatorColor: line, enableResize: true } },
      grid: { vertLines: { color: `${line}80` }, horzLines: { color: `${line}80` } },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: line, visible: true },
      leftPriceScale: { borderColor: line, visible: false },
      timeScale: { borderColor: line, timeVisible: true, secondsVisible: false, rightOffset: 4 },
      localization: { priceFormatter: (p: number) => indian(p, Math.abs(p) < 10 ? 4 : 2) },
    });
    chart.current = c;
    const last = (s: (typeof aligned.series)[number]) => { for (let k = s.bars.length - 1; k >= 0; k--) if (s.bars[k]) return s.bars[k]!.c; return null; };
    const scales = scaleIds(aligned.series.map(last));
    c.priceScale("left").applyOptions({ visible: st.norm === "abs" && scales.includes("left") });
    series.current = aligned.series.map((s, i) => {
      const scale = st.norm !== "abs" ? "right" : scales[i];
      const common = { priceScaleId: scale, priceLineVisible: false, lastValueVisible: i < 2 || st.norm !== "abs", title: short(s.id) };
      if (i === 0 && st.mode === "candles") {
        const up = css("--up") || "#22C55E", down = css("--down") || "#EF4444";
        return c.addSeries(CandlestickSeries, { ...common, upColor: up, downColor: down, borderVisible: false, wickUpColor: up, wickDownColor: down });
      }
      return c.addSeries(LineSeries, { ...common, color: COLORS[i], lineWidth: 2 });
    });
    lower.current = null;
    if (st.overlay !== "none" && aligned.series.length >= 2 && st.a !== st.b) {
      const s = c.addSeries(LineSeries, { color: "#F43F5E", lineWidth: 2, priceLineVisible: false,
        title: st.overlay === "diff" ? `A − B${st.unit === "pct" ? " %" : ""}` : "A ÷ B" }, 1);
      s.createPriceLine({ price: st.overlay === "diff" ? 0 : 1, color: text, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: st.overlay === "diff" ? "0" : "1" });
      lower.current = s;
      c.panes()[1]?.setHeight(150);
    }
    c.subscribeCrosshairMove((p) => {
      if (!p.time) { setCursor(null); return; }
      const t = fromT(p.time);
      setCursor(grid.current.t.indexOf(t));
    });
    let busy = false;
    let alive = true;                         // async loads may finish after this chart was removed
    c.timeScale().subscribeVisibleLogicalRangeChange((r) => {
      if (!r || busy || !alive) return;
      const n = grid.current.t.length;
      if (r.from < 8) {
        busy = true;
        const before = grid.current.t.length;
        cb.current.onNearStart().then((added) => {
          // keep the user's view where it was after older bars are prepended
          requestAnimationFrame(() => {
            if (!alive) return;
            const grew = grid.current.t.length - before;
            if (added && grew > 0) c.timeScale().setVisibleLogicalRange({ from: r.from + grew, to: r.to + grew });
            busy = false;
          });
        }).catch(() => { busy = false; });
      } else if (r.to > n - 3) cb.current.onNearEnd();
    });
    return () => { alive = false; c.remove(); chart.current = null; series.current = []; lower.current = null; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [structure]);

  // data
  useEffect(() => {
    const c = chart.current;
    if (!c) return;
    const muted = css("--muted") || "#8A9BB8";
    aligned.series.forEach((s, i) => {
      const api = series.current[i];
      if (!api) return;
      const base = baseValue(s.bars);
      const markers: SeriesMarker<Time>[] = [];
      if (i === 0 && st.mode === "candles") {
        api.setData(s.bars.flatMap((b, k) => {
          if (!b) return [];
          const nb = normBar(b, base, st.norm);
          if (!nb) return [];
          const f = s.filled[k];
          return [{ time: T(b.t), open: nb.o, high: nb.h, low: nb.l, close: nb.c, ...(f ? { color: muted, wickColor: muted, borderColor: muted } : {}) }];
        }));
      } else {
        api.setData(s.bars.flatMap((b) => {
          if (!b) return [];
          const v = normValue(b.c, base, st.norm);
          return v === null ? [] : [{ time: T(b.t), value: v }];
        }));
      }
      s.filled.forEach((f, k) => { if (f) markers.push({ time: T(aligned.t[k]), position: "inBar", shape: "circle", color: muted, size: 0.4 }); });
      for (const r of data[s.id]?.rolls ?? []) markers.push({ time: T(r.t), position: "aboveBar", shape: "arrowDown", color: COLORS[i], text: `roll → ${short(r.to)}` });
      markers.sort((x, y) => (x.time as number) - (y.time as number));
      createSeriesMarkers(api, markers);
    });
    if (lower.current && overlayVals) {
      lower.current.setData(overlayVals.flatMap((v, k) => (v === null ? [] : [{ time: T(aligned.t[k]), value: v }])));
    }
  }, [aligned, st.mode, st.norm, overlayVals, data, structure]);

  // legend: values at the cursor (or the last bar)
  const k = cursor !== null && cursor >= 0 ? cursor : aligned.t.length - 1;
  const t = aligned.t[k];
  return (
    <div className="panel p-2">
      <div className="mb-1 flex flex-wrap items-center gap-x-4 gap-y-1 px-1 text-[12.5px]" data-testid="compare-legend">
        <span className="num text-muted">{t ? new Date(t + IST_MS).toISOString().slice(0, 16).replace("T", " ") : "--"} IST</span>
        {aligned.series.map((s, i) => {
          const b = s.bars[k];
          const base = baseValue(s.bars);
          const v = b ? normValue(b.c, base, st.norm) : null;
          return (
            <span key={s.id} className="inline-flex items-center gap-1.5" data-testid="compare-legend-item" data-id={s.id}>
              <span className="h-2 w-2 rounded-full" style={{ background: COLORS[i] }} aria-hidden />
              <span className="font-semibold">{short(s.id)}</span>
              <span className="num">{fmt(b?.c)}</span>
              {st.norm !== "abs" && <span className="num text-muted">({fmt(v)}{st.norm === "pct" ? "%" : ""})</span>}
              {s.filled[k] && <span className="text-[11px] text-muted" title="No bar at this time: the previous bar is carried forward (max 1 bar)">filled</span>}
            </span>
          );
        })}
        {overlayVals && (
          <span className="inline-flex items-center gap-1.5 font-semibold" data-testid="compare-legend-diff">
            {st.overlay === "diff" ? "A − B" : "A ÷ B"}
            <span className={`num ${(overlayVals[k] ?? 0) > (st.overlay === "diff" ? 0 : 1) ? "text-up" : "text-down"}`}>
              {overlayVals[k] === null || overlayVals[k] === undefined ? "--"
                : st.overlay === "ratio" ? overlayVals[k]!.toFixed(5) : `${overlayVals[k]! > 0 ? "+" : ""}${fmt(overlayVals[k])}${st.unit === "pct" ? "%" : ""}`}
            </span>
          </span>
        )}
      </div>
      <div ref={el} className="h-[min(68vh,620px)] min-h-[360px] w-full" data-testid="compare-chart" />
    </div>
  );
}
