import { useQuery } from "@tanstack/react-query";
import { Pause, Play, SkipBack, SkipForward, ZoomIn, ZoomOut } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ChainTable } from "../components/chain/ChainTable";
import { ErrorState, EmptyState, PageTitle, Segmented, Select, Skeleton } from "../components/ui";
import { api, fetchInWorker, qs, useConfig, useExpiries } from "../lib/api";
import { frameChain } from "../lib/chainCalc";
import { indian, timeIST } from "../lib/format";
import { usePrefs } from "../lib/store";

const SPEEDS = [1, 5, 20];

export default function HistoryPage() {
  const cfg = useConfig();
  const p = usePrefs();
  const [params, setParams] = useSearchParams();
  const symbols: string[] = cfg.data?.indices ?? ["NIFTY"];
  const symbol = params.get("s") ?? symbols[0] ?? "NIFTY";
  const dates = useQuery({ queryKey: ["dates", symbol], queryFn: () => api<string[]>(`/api/dates?symbol=${symbol}`) });
  const date = params.get("d") ?? dates.data?.[0] ?? "";
  const exps = useExpiries(date ? symbol : "", date);
  const expiry = params.get("e") ?? exps.data?.[0] ?? "";
  const [zoom, setZoom] = useState<{ from: string; to: string } | null>(null);
  const [strikes, setStrikes] = useState(10);

  const hq = useQuery({
    queryKey: ["hist", symbol, expiry, date, zoom?.from, zoom?.to, zoom ? strikes : 0],
    enabled: !!(symbol && expiry && date),
    queryFn: () => fetchInWorker(`/api/history/chain?${qs({ symbol, expiry, date, res: zoom ? 1 : 60, from: zoom?.from, to: zoom?.to, strikes: zoom ? strikes : undefined })}`),
    staleTime: 5 * 60_000,
  });
  const h = hq.data;
  const times: number[] = useMemo(() => {
    if (!h) return [];
    const step = h.res * 1000;
    const out: number[] = [];
    for (let t = h.from - (h.from % step); t <= h.to; t += step) out.push(t);
    return out;
  }, [h]);
  const [idx, setIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  useEffect(() => { setIdx(0); setPlaying(false); }, [h]);
  useEffect(() => {
    if (!playing) return;
    // 1x = one frame per second of wall time at the current resolution
    const t = setInterval(() => setIdx((i) => (i + 1 >= times.length ? (setPlaying(false), i) : i + 1)), 1000 / speed);
    return () => clearInterval(t);
  }, [playing, speed, times.length]);
  const t = times[idx];
  const chain = useMemo(() => (h && t ? frameChain(h, t) : null), [h, t]);
  const set = (k: string, v: string) => { const n = new URLSearchParams(params); n.set(k, v); if (k === "s") { n.delete("d"); n.delete("e"); } if (k === "d") n.delete("e"); setParams(n); setZoom(null); };
  const stepMs = (h?.res ?? 60) * 1000;
  const stepBy = (ms: number) => setIdx((i) => Math.max(0, Math.min(times.length - 1, i + Math.round(ms / stepMs) || Math.sign(ms))));
  const hhmm = (ms: number) => new Date(ms).toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" });

  return (
    <div>
      <PageTitle>History</PageTitle>
      <div className="panel mb-3 flex flex-wrap items-center gap-2 p-2.5">
        <Select label="Symbol" value={symbol} onChange={(v) => set("s", v)} options={symbols.map((s) => ({ value: s, label: s }))} />
        <Select label="Recorded date" value={date} onChange={(v) => set("d", v)} options={(dates.data ?? []).map((d) => ({ value: d, label: d }))} />
        <Select label="Expiry" value={expiry} onChange={(v) => set("e", v)} options={(exps.data ?? []).map((e) => ({ value: e, label: e }))} />
        <Segmented label="Baseline" value={p.baseline} onChange={(v) => p.set({ baseline: v })} options={[{ value: "open", label: "vs open" }, { value: "prev", label: "vs prev close" }]} />
        {zoom ? (
          <button className="btn-ghost" onClick={() => setZoom(null)}><ZoomOut className="h-4 w-4" /> Back to 1-minute</button>
        ) : (
          <div className="flex items-center gap-2">
            <button className="btn-ghost" disabled={!t} onClick={() => t && setZoom({ from: hhmm(t - 5 * 60_000), to: hhmm(t + 5 * 60_000) })}>
              <ZoomIn className="h-4 w-4" /> Per-second (±5 min, all strikes)
            </button>
            <button className="btn-ghost" disabled={!t} onClick={() => t && setZoom({ from: hhmm(t - 15 * 60_000), to: hhmm(t + 15 * 60_000) })}>
              <ZoomIn className="h-4 w-4" /> Per-second (±15 min, ATM ±{strikes})
            </button>
            <input aria-label="Strikes around ATM for 30-minute zoom" type="number" min={1} max={60} value={strikes}
              onChange={(e) => setStrikes(Number(e.target.value) || 10)} className="field w-16" />
          </div>
        )}
      </div>

      {hq.isLoading || dates.isLoading ? <Skeleton rows={10} /> : hq.error ? <ErrorState error={hq.error} onRetry={() => hq.refetch()} /> :
        !h || !times.length ? <EmptyState title="Nothing recorded for this selection" hint="Pick another date or expiry. Only days the recorder was running are listed." /> : (
          <>
            <div className="panel mb-3 p-3">
              <div className="mb-2 flex flex-wrap items-center gap-2">
                <button className="icon-btn" aria-label="Step back 1 minute" onClick={() => stepBy(-60_000)}><SkipBack className="h-5 w-5" /></button>
                <button className="btn" onClick={() => setPlaying((x) => !x)} aria-label={playing ? "Pause" : "Play"}>
                  {playing ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}{playing ? "Pause" : "Play"}
                </button>
                <button className="icon-btn" aria-label="Step forward 1 minute" onClick={() => stepBy(60_000)}><SkipForward className="h-5 w-5" /></button>
                <button className="btn-ghost" onClick={() => stepBy(-1000)} disabled={h.res !== 1}>−1s</button>
                <button className="btn-ghost" onClick={() => stepBy(1000)} disabled={h.res !== 1}>+1s</button>
                <Segmented label="Speed" value={String(speed)} onChange={(v) => setSpeed(Number(v))} options={SPEEDS.map((s) => ({ value: String(s), label: `${s}x` }))} />
                <span className="num ml-auto text-[18px] font-semibold">{t ? timeIST(t, p.tz) : "—"}</span>
                {chain?.spot && <span className="num text-[15px] text-muted">Spot {indian(chain.spot, 2)}</span>}
                <span className="text-[12px] text-muted">{h.res === 1 ? "1-second" : "1-minute"} frames</span>
              </div>
              <div className="relative">
                <input type="range" min={0} max={times.length - 1} value={idx} onChange={(e) => { setIdx(Number(e.target.value)); setPlaying(false); }}
                  className="w-full" aria-label="Playback position" />
                {/* gap markers */}
                <div aria-hidden className="pointer-events-none absolute inset-x-0 -bottom-1 h-1.5">
                  {(h.gaps ?? []).map((g: any, i: number) => {
                    const a = Math.max(0, (g.start - h.from) / (h.to - h.from)), b = Math.min(1, (g.end - h.from) / (h.to - h.from));
                    return <span key={i} title={`gap ${g.reason}`} className="absolute h-full rounded bg-down" style={{ left: `${a * 100}%`, width: `${Math.max(0.4, (b - a) * 100)}%` }} />;
                  })}
                </div>
              </div>
              {(h.gaps ?? []).length > 0 && <div className="mt-2 text-[12px] text-down">{h.gaps.length} recording gap(s) in this window (red marks)</div>}
            </div>
            {chain && <ChainTable chain={chain} rows={chain.rows} columns={p.columns.concat([`${p.baseline === "prev" ? "dprev" : "dopen"}_iv`, `${p.baseline === "prev" ? "dprev" : "dopen"}_vega`].filter((c) => !p.columns.includes(c)))}
              flash={new Map()} flashSeq={0} onStrike={() => {}} />}
          </>
        )}
    </div>
  );
}
