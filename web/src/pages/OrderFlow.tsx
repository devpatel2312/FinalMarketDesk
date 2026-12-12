// Options Order-Flow Chart page (docs/SPEC.md "UI REQUIREMENTS"): /orderflow and /crypto/orderflow.
// React renders the controls and the top bar (refreshed <= 4x/s from OrderFlowState); the chart itself
// is driven by OrderFlowChart's requestAnimationFrame loop.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Moon, Pause, Pin, Play, SlidersHorizontal, Square, Sun } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ErrorState, Segmented, Skeleton } from "../components/ui";
import { api, qs } from "../lib/api";
import { applyTheme, usePrefs } from "../lib/store";
import { OrderFlowChart } from "../orderflow/OrderFlowChart";
import { OrderFlowSocket, type SockState } from "../orderflow/socket";
import { compact, OrderFlowState } from "../orderflow/state";
import type { CandleProfile, ChartCandle, OfConfig, ReplayInfo, Selection, ServerMsg, Stats, Status } from "../orderflow/types";

// history loaded per chart timeframe (days); must stay within the server's MAX_RANGE_DAYS
const RANGE_DAYS: Record<string, number> = { "1m": 7, "3m": 10, "5m": 15, "15m": 31, "30m": 31, "1h": 31, "2h": 62, "3h": 62,
  "4h": 62, "1d": 730, "3d": 1460, "1w": 2920, "1mo": 3650 };
const TF_LABEL: Record<string, string> = { "1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "2h": "2h",
  "3h": "3h", "4h": "4h", "1d": "1D", "3d": "3D", "1w": "1W", "1mo": "1M" };
const CHART_REFRESH_MS = 60_000;       // 30m .. 1M charts get no live footprint pushes: reload their candles
const IST_FMT = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", day: "2-digit", month: "2-digit", year: "numeric",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const fmtTs = (ms: number | null | undefined) => (ms ? IST_FMT.format(new Date(ms)).replace(",", "") : "—");
const shortExp = (e: string) => new Date(`${e}T00:00:00Z`).toLocaleDateString("en-IN", { day: "2-digit", month: "short", timeZone: "UTC" });

const PHONE_MQ = "(max-width: 767.98px)";
/** true below Tailwind's md breakpoint - phones get a layout of their own, not a shrunken desktop */
function usePhone(): boolean {
  const [m, setM] = useState(() => typeof window !== "undefined" && window.matchMedia(PHONE_MQ).matches);
  useEffect(() => {
    const q = window.matchMedia(PHONE_MQ);
    const on = () => setM(q.matches);
    q.addEventListener("change", on);
    return () => q.removeEventListener("change", on);
  }, []);
  return m;
}

interface Summary { stats: Stats | null; status: Status | null; selection: Selection | null; state: string; snapshotTs: number | null; bucket: number | null }

/** Summary for React, sampled from the state at most every 250 ms (never per WS message). */
function useSummary(st: OrderFlowState): Summary {
  const [s, set] = useState<Summary>({ stats: null, status: null, selection: null, state: "CONNECTING", snapshotTs: null, bucket: null });
  useEffect(() => {
    let v = -1;
    const id = setInterval(() => {
      if (st.summaryV === v) return;
      v = st.summaryV;
      set({ stats: st.stats, status: st.status, selection: st.selection, state: st.state, snapshotTs: st.snapshotTs, bucket: st.bucket });
    }, 250);
    return () => clearInterval(id);
  }, [st]);
  return s;
}

export default function OrderFlowPage({ crypto = false }: { crypto?: boolean }) {
  const [params, setParams] = useSearchParams();
  const qc = useQueryClient();
  const symbol = (params.get("s") ?? (crypto ? "BTC" : "NIFTY")).toUpperCase();
  const pinFromChain = params.get("e");
  const strikeParam = params.get("k");
  const [mode, setMode] = useState<"live" | "replay">("live");
  const [tf, setTf] = useState("1m");
  const [ladderOn, setLadderOn] = useState(true);
  const [filter, setFilter] = useState<string[] | null>(null);
  const [conn, setConn] = useState<SockState>("connecting");
  const [wsError, setWsError] = useState<string | null>(null);
  const [candleErr, setCandleErr] = useState<unknown>(null);
  const [replayGen, setReplayGen] = useState(0);
  const [reload, setReload] = useState(0);
  const phone = usePhone();
  const [vpOn, setVpOn] = useState(true);
  const [deltaOn, setDeltaOn] = useState(true);
  const [moreOpen, setMoreOpen] = useState(false);
  const [approxJobs, setApproxJobs] = useState<Record<string, { state: string; done?: number; total?: number }>>({});
  const theme = usePrefs((p) => p.theme);
  const setPrefs = usePrefs((p) => p.set);
  const cfg = useQuery({ queryKey: ["of-config"], queryFn: () => api<OfConfig>("/api/orderflow/config"), staleTime: Infinity });
  const indices = useQuery({ queryKey: ["of-indices"], queryFn: () => api("/api/orderflow/indices"),
    refetchInterval: (q) => (Object.values((q.state.data as any)?.markets ?? {}).some((m: any) => m.state === "starting") ? 3000 : 60_000) });
  const market = crypto ? "crypto" : "india";
  const st = useMemo(() => new OrderFlowState(cfg.data?.ui.ladder_flash_ms, cfg.data?.ui.ladder_fade_ms),
    // a fresh state per chart / mode / replay run
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [symbol, mode, replayGen, cfg.data]);
  const sock = useRef<OrderFlowSocket | null>(null);
  const sum = useSummary(st);
  useEffect(() => {                         // spec: dark by default (config ui.theme) unless the user chose a theme
    if (theme !== "system" || !cfg.data) return;
    applyTheme(cfg.data.ui.theme);
    return () => applyTheme("system");
  }, [theme, cfg.data]);

  // ---- websocket
  useEffect(() => {
    if (!cfg.data) return;
    setWsError(null);
    const s = new OrderFlowSocket(symbol, mode, tf, (m: ServerMsg) => {
      if (m.type === "snapshot") st.applySnapshot(m);
      else if (m.type === "diff") st.applyDiff(m);
      else if (m.type === "status") st.applyStatus(m);
      else if (m.type === "selection") st.applySelection(m.selection);
      else if (m.type === "error") setWsError(m.error);
    }, setConn);
    s.connect();
    sock.current = s;
    return () => { s.close(); sock.current = null; };
    // tf changes go through setTf below, not a reconnect
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [st, cfg.data]);

  // ---- candles (history + footprint) for the timeframe
  useEffect(() => {
    if (!cfg.data) return;
    sock.current?.setTf(tf);
    let stop = false;
    setCandleErr(null);
    const to = Date.now() + 60_000;
    const exps = filter?.join(",");                // one expiry filter for footprint, profile and ladder
    const load = () => api<{ candles: ChartCandle[] }>(`/api/orderflow/candles/${encodeURIComponent(symbol)}?${qs({
      tf, mode, cells: true, from: to - RANGE_DAYS[tf] * 86_400_000, to, expiries: exps })}`)
      .then((r) => { if (!stop) st.setCandles(r.candles); })
      .catch((e) => { if (!stop) setCandleErr(e); });
    load();
    api<{ profiles: CandleProfile[] }>(`/api/orderflow/profile/${encodeURIComponent(symbol)}?${qs({ tf, mode, from: to - RANGE_DAYS[tf] * 86_400_000, to, expiries: exps })}`)
      .then((r) => { if (!stop) { st.profiles.clear(); st.applyProfiles(r.profiles); } })
      .catch(() => undefined);                       // verdicts for the candle card; live ones arrive over the WS
    const live = cfg.data.timeframes.includes(tf);
    const id = live ? null : setInterval(load, CHART_REFRESH_MS);
    return () => { stop = true; if (id) clearInterval(id); };
  }, [st, tf, symbol, mode, cfg.data, reload, filter]);

  // ---- approximate historical footprint (India): queue the loaded range, poll progress, reload when done
  const backfill = (tradingDays: number) => {
    const to = Date.now() + 60_000;
    const ha = cfg.data!.historical_approx;
    const maxBack = crypto ? ha.crypto_max_days_back ?? ha.max_days_back : ha.max_days_back;
    // India trades 5 days a week: N trading days need ~N x 7/5 calendar days (+2 for a holiday); crypto every day
    const days = Math.min(maxBack, crypto ? tradingDays : Math.ceil(tradingDays * 7 / 5) + 2);
    api<{ approx_jobs: Record<string, string> }>(`/api/orderflow/candles/${encodeURIComponent(symbol)}?${qs({
      tf: "15m", mode, approx: true, from: to - days * 86_400_000, to })}`)
      .then((r) => setApproxJobs(Object.fromEntries(Object.entries(r.approx_jobs).map(([d, s]) => [d, { state: s }]))))
      .catch((e) => setCandleErr(e));
  };
  useEffect(() => {
    const open = Object.entries(approxJobs).filter(([, j]) => j.state === "queued" || j.state === "running");
    if (!open.length) return;
    const id = setTimeout(async () => {
      const next = { ...approxJobs };
      let finished = false;
      for (const [d] of open) {
        const j = await api<{ state: string; done?: number; total?: number }>(`/api/orderflow/approx/${encodeURIComponent(symbol)}?date=${d}`).catch(() => null);
        if (j) { if (j.state === "done") finished = true; next[d] = j; }
      }
      setApproxJobs(next);
      if (finished) setReload((x) => x + 1);
    }, 3000);
    return () => clearTimeout(id);
  }, [approxJobs, symbol]);
  useEffect(() => setApproxJobs({}), [symbol]);

  // ---- arriving from the option chain: that expiry starts pinned
  const pinned = useRef(false);
  useEffect(() => {
    if (!pinFromChain || pinned.current || mode !== "live") return;
    pinned.current = true;
    api(`/api/orderflow/expiries/${encodeURIComponent(symbol)}/pin`, { method: "POST", body: JSON.stringify({ expiry: pinFromChain }) })
      .then((sel) => st.applySelection(sel)).catch(() => undefined);
  }, [pinFromChain, symbol, mode, st]);

  useEffect(() => { sock.current?.send({ op: "expiries", list: filter }); }, [filter]);
  useEffect(() => { setFilter(null); }, [symbol]);

  const marketInfo = (indices.data as any)?.markets?.[market];
  const segments: Record<string, string[]> = marketInfo?.segments ?? {};
  const favourites = (cfg.data?.favourites ?? []).filter((f) => Object.values(segments).some((l) => l.includes(f)));
  const setSymbol = (s: string) => setParams({ s: s.toUpperCase() });

  if (cfg.error) return <ErrorState error={cfg.error} onRetry={() => cfg.refetch()} />;
  if (!cfg.data) return <Skeleton rows={8} />;
  const stats = sum.stats, status = sum.status;
  const mapping = stats?.mapping_mode ?? cfg.data.mapping_mode;
  const toggleExpiry = async (e: string, selected: boolean, isPinned: boolean) => {
    const op = selected || isPinned ? "unpin" : "pin";
    const sel = await api<Selection>(`/api/orderflow/expiries/${encodeURIComponent(symbol)}/${op}`, { method: "POST", body: JSON.stringify({ expiry: e }) });
    st.applySelection(sel);
  };

  return (
    <div className="flex min-h-[calc(100dvh-24px)] flex-col gap-2 pt-2 md:h-[calc(100dvh-16px)] md:min-h-0">
      {/* ---- controls */}
      <div className={phone ? "flex shrink-0 flex-col gap-2" : "panel flex shrink-0 flex-nowrap items-center gap-2 overflow-x-auto p-2"}>
      <div className={phone ? "panel flex items-center gap-2 p-2" : "contents"}>
        <Link to={`${crypto ? "/crypto" : ""}/chain?${qs({ s: symbol, e: pinFromChain })}`} className="raised inline-flex h-[34px] items-center gap-1 px-2.5 text-[13px] text-muted hover:text-ink">
          <ArrowLeft className="h-4 w-4" aria-hidden /><span className="hidden md:inline">Chain</span>
        </Link>
        <SymbolPicker value={symbol} segments={segments} onPick={setSymbol} />
        {phone && <TfSelect value={tf} onChange={setTf} options={cfg.data.chart_timeframes ?? cfg.data.timeframes} />}
        {phone && (
          <button className={`raised ml-auto grid h-[34px] w-[34px] shrink-0 place-items-center ${moreOpen ? "text-accent" : "text-muted"}`}
            aria-label="More controls" aria-expanded={moreOpen} onClick={() => setMoreOpen(!moreOpen)}><SlidersHorizontal className="h-4 w-4" /></button>
        )}
      </div>
      
      {(!phone || moreOpen) && (
      <div className={phone ? "panel flex shrink-0 flex-wrap items-center gap-2 p-2" : "contents"}>
        <div className="flex flex-wrap gap-1" role="tablist" aria-label="Favourites">
          {favourites.map((f) => (
            <button key={f} role="tab" aria-selected={f === symbol} onClick={() => setSymbol(f)}
              className={`rounded-md px-2.5 py-1 text-[13px] font-semibold ${f === symbol ? "bg-accent text-white" : "raised text-muted hover:text-ink"}`}>{f}</button>
          ))}
        </div>
        {!phone && <TfSelect value={tf} onChange={setTf} options={cfg.data.chart_timeframes ?? cfg.data.timeframes} />}
        <Segmented label="Mapping" value={mapping} onChange={(m) => sock.current?.send({ op: "mapping", mode: m })}
          options={[{ value: "implied", label: "Implied" }, { value: "strike", label: "Strike" }]} />
        <Toggle on={ladderOn} set={setLadderOn} label="Ladder" />
        <Toggle on={vpOn} set={setVpOn} label="VP" />
        <Toggle on={deltaOn} set={setDeltaOn} label="Δ pane" />
        <Segmented label="Data" value={mode} onChange={(m) => { setMode(m); if (m === "live") api("/api/orderflow/replay/stop", { method: "POST" }).catch(() => undefined); }}
          options={[{ value: "live", label: "Live" }, { value: "replay", label: "Replay" }]} />
        <button className="raised ml-auto grid h-[34px] w-[34px] place-items-center text-muted hover:text-ink" aria-label="Toggle theme"
          onClick={() => { const t = theme === "light" ? "dark" : "light"; setPrefs({ theme: t }); applyTheme(t); }}>
          {theme === "light" ? <Moon className="h-4 w-4" /> : <Sun className="h-4 w-4" />}
        </button>
      </div>
      )}
      </div>

      {/* ---- top bar */}
      <TopBar stats={stats} status={status} state={sum.state} snapshotTs={sum.snapshotTs} conn={conn} rtt={sock.current?.rttMs ?? null} mode={mode} phone={phone} />

      {/* ---- one fixed-height row (no layout shift): expiries + backfill in live mode, the replay bar in replay */}
      <div className="h-[42px] shrink-0">
        {mode === "live" ? (
          <ExpiryBar sel={sum.selection} filter={filter} setFilter={setFilter} onToggle={toggleExpiry}
            extra={cfg.data.historical_approx.enabled ? <ApproxControl jobs={approxJobs} onStart={backfill} crypto={crypto} /> : null} />
        ) : (
          <ReplayBar market={market} info={status?.replay ?? null}
            onStarted={() => { qc.invalidateQueries({ queryKey: ["of-indices"] }); setReplayGen((g) => g + 1); }} />
        )}
      </div>

      {/* ---- chart + candle profile panel (notices overlay the chart, so they never move the layout) */}
      <div className={`flex gap-2 ${phone ? "flex-col" : "min-h-[380px] flex-1"}`}>
      <div className={`panel relative min-w-0 flex-1 overflow-hidden p-1 dark:border-[#1e2738] dark:bg-[#070b14] ${phone ? "h-[64dvh] flex-none" : ""}`}>
        {(wsError || candleErr || (marketInfo && marketInfo.state !== "ready" && mode === "live")) && (
          <div className="absolute left-1/2 top-10 z-10 -translate-x-1/2 rounded-lg border border-line bg-surface px-3 py-1.5 text-[13px] shadow"
            role={wsError || candleErr ? "alert" : "status"}>
            <span className={wsError || candleErr ? "text-down" : "text-muted"}>
              {wsError ?? (candleErr as Error | null)?.message
                ?? `${market === "india" ? "India" : "Crypto"} order flow: ${marketInfo?.state}${marketInfo?.error ? ` – ${marketInfo.error}` : "…"}`}
            </span>
          </div>
        )}
        <OrderFlowChart st={st} cfg={cfg.data} symbol={symbol} mode={mode} expiries={filter} tf={tf}
          toggles={{ ladder: ladderOn, footprint: true, highlightStrike: strikeParam ? Number(strikeParam) : null,
            vp: vpOn, zones: false, dpoc: false, delta: deltaOn }} />
        <LiveBadge state={sum.state} conn={conn} mode={mode} />
        {!phone && <Legend cfg={cfg.data} />}
      </div>
      </div>
    </div>
  );
}

function TfSelect({ value, onChange, options }: { value: string; onChange: (v: string) => void; options: string[] }) {
  return (
    <select className="field h-[34px] w-[84px] shrink-0 font-semibold" value={value} aria-label="Timeframe"
      onChange={(e) => onChange(e.target.value)}>
      {options.map((t) => <option key={t} value={t}>{TF_LABEL[t] ?? t}</option>)}
    </select>
  );
}

function Toggle({ on, set, label }: { on: boolean; set: (v: boolean) => void; label: string }) {
  return (
    <button type="button" aria-pressed={on} onClick={() => set(!on)}
      className={`h-[34px] shrink-0 whitespace-nowrap rounded-md px-2.5 text-[13px] font-semibold ${on ? "bg-accent/15 text-accent" : "raised text-muted line-through decoration-1"}`}>
      {label}
    </button>
  );
}

function SymbolPicker({ value, segments, onPick }: { value: string; segments: Record<string, string[]>; onPick: (s: string) => void }) {
  const [text, setText] = useState(value);
  useEffect(() => setText(value), [value]);
  const all = useMemo(() => Object.entries(segments).flatMap(([seg, l]) => l.map((u) => ({ u, seg }))), [segments]);
  return (
    <form className="flex items-center" onSubmit={(e) => { e.preventDefault(); if (all.some((x) => x.u === text.toUpperCase())) onPick(text); }}>
      <input className="field h-[34px] w-[104px] uppercase md:w-[150px]" list="of-symbols" value={text} aria-label="Symbol"
        onChange={(e) => { setText(e.target.value); const v = e.target.value.toUpperCase(); if (all.some((x) => x.u === v)) onPick(v); }}
        onFocus={(e) => e.target.select()} placeholder="Symbol" />
      <datalist id="of-symbols">
        {all.map((x) => <option key={x.u} value={x.u}>{x.seg}</option>)}
      </datalist>
    </form>
  );
}

function TopBar({ stats, status, state, snapshotTs, conn, rtt, mode, phone }:
  { stats: Stats | null; status: Status | null; state: string; snapshotTs: number | null; conn: SockState; rtt: number | null; mode: string; phone: boolean }) {
  const sup = stats?.support_dq ?? 0, res = stats?.resistance_dq ?? 0;
  const tot = sup + res || 1;
  const net = stats?.session_net_delta ?? 0;
  const live = conn === "open" && (state === "LIVE" || state === "REPLAY");
  if (phone) return (                                   // phone: the three numbers that matter, large and on one line
    <div className="panel flex h-[48px] shrink-0 items-center justify-between gap-3 px-3">
      <span className="text-[12px] text-muted">LTP <b className="num block text-[16px] leading-5 text-ink">{stats?.spot?.toLocaleString("en-IN", { maximumFractionDigits: 2 }) ?? "—"}</b></span>
      <span className="flex h-2 min-w-0 flex-1 overflow-hidden rounded-full bg-raised" title="support vs resistance on screen">
        <i className="h-full bg-up" style={{ width: `${(sup / tot) * 100}%` }} /><i className="h-full bg-down" style={{ width: `${(res / tot) * 100}%` }} />
      </span>
      <span className="text-right text-[12px] text-muted">Net Δ <b className={`num block text-[16px] leading-5 ${net >= 0 ? "text-up" : "text-down"}`}>{net >= 0 ? "+" : ""}{compact(net)}</b></span>
      {state === "MARKET_CLOSED" && <span className="rounded-full bg-[#f59e0b]/20 px-2 py-0.5 text-[11px] font-semibold text-[#fbbf24]">Closed</span>}
    </div>
  );
  return (
    <div className="panel flex h-[64px] shrink-0 flex-col justify-center gap-1 overflow-hidden px-3 text-[13.5px]">
     <div className="flex flex-nowrap items-center gap-x-5 overflow-x-auto whitespace-nowrap">
      <span>LTP <b className="num text-[15px]">{stats?.spot?.toLocaleString("en-IN", { maximumFractionDigits: 2 }) ?? "—"}</b></span>
      <span className="flex flex-wrap gap-x-3 text-muted">
        {Object.entries(stats?.forwards ?? {}).map(([e, f]) => (
          <span key={e} title={`forward via ${f.method}, basis ${f.basis.toFixed(2)}`}>F {shortExp(e)} <b className="num text-ink">{f.F.toLocaleString("en-IN", { maximumFractionDigits: 1 })}</b></span>
        ))}
      </span>
      <span className="flex min-w-[220px] items-center gap-2" title="Total resting delta-weighted quantity on screen">
        <span className="num text-up">{compact(sup)}</span>
        <span className="flex h-2 flex-1 overflow-hidden rounded-full bg-raised">
          <i className="h-full bg-up" style={{ width: `${(sup / tot) * 100}%` }} />
          <i className="h-full bg-down" style={{ width: `${(res / tot) * 100}%` }} />
        </span>
        <span className="num text-down">{compact(res)}</span>
      </span>
      <span>Net Δ <b className={`num ${net >= 0 ? "text-up" : "text-down"}`}>{net >= 0 ? "+" : ""}{compact(net)}</b></span>
     </div>
     <div className="flex h-[22px] flex-nowrap items-center justify-end gap-3 whitespace-nowrap">
        {state === "MARKET_CLOSED" && (
          <span className="rounded-full bg-[#f59e0b]/20 px-2.5 py-0.5 text-[12.5px] font-semibold text-[#b45309] dark:text-[#fbbf24]" role="status">
            Market closed – last session snapshot ({fmtTs(snapshotTs)})
          </span>
        )}
        {state === "STALE" && <span className="rounded-full bg-down/20 px-2.5 py-0.5 text-[12.5px] font-semibold text-down" role="status">Stale data</span>}
        {mode === "replay" && <span className="rounded-full bg-accent/20 px-2.5 py-0.5 text-[12.5px] font-semibold text-accent">Replay {fmtTs(status?.replay?.position_ms)}</span>}
        <span className="flex items-center gap-1.5 text-muted">
          <i className={`h-2 w-2 rounded-full ${live ? "bg-up" : conn === "open" ? "bg-[#f59e0b]" : "bg-down"}`} aria-hidden />
          {conn === "open" ? (state || "—") : conn}
        </span>
        <span className="num text-muted" title="exchange → server latency / browser round trip">
          {status?.latency_ms == null ? "—" : status.latency_ms < 0 ? "~0 ms (clock skew)" : `${Math.round(status.latency_ms)} ms`}{rtt != null ? ` · rtt ${Math.round(rtt)} ms` : ""}
        </span>
        <span className="num text-muted">{status?.msg_rate != null ? `${Math.round(status.msg_rate)} msg/s` : ""}</span>
     </div>
    </div>
  );
}

function ApproxControl({ jobs, onStart, crypto }: { jobs: Record<string, { state: string; done?: number; total?: number }>;
  onStart: (days: number) => void; crypto: boolean }) {
  const [days, setDays] = useState(5);
  const list = Object.entries(jobs).sort(([a], [b]) => a.localeCompare(b));
  return (
    <span className="flex items-center gap-1.5">
      <button className="raised rounded-full px-2 py-0.5" onClick={() => onStart(days)}
        title={crypto ? "Rebuild an approximate footprint from Binance option 1-minute candles (about 1-2 min per day)"
          : "Rebuild an approximate footprint from Nubra 1-second history (about 4 min per trading day)"}>
        Backfill approx.
      </button>
      <select className="field h-[24px] rounded-full px-1.5 py-0 text-[12px]" value={days} aria-label="Backfill days"
        onChange={(e) => setDays(Number(e.target.value))}>
        {[1, 3, 5, 10, 20].map((n) => <option key={n} value={n}>{n} {crypto ? "day" : "trading day"}{n > 1 ? "s" : ""}</option>)}
      </select>
      {list.map(([d, j]) => (
        <span key={d} className={`num rounded-full px-2 py-0.5 ${j.state === "done" ? "bg-up/15 text-up" : j.state === "error" || j.state === "unsupported" ? "bg-down/15 text-down" : "bg-accent/15 text-accent"}`}>
          {d.slice(5)} {j.state === "running" && j.total ? `${j.done}/${j.total}` : j.state}
        </span>
      ))}
    </span>
  );
}

function ExpiryBar({ sel, filter, setFilter, onToggle, extra }:
  { sel: Selection | null; filter: string[] | null; setFilter: (f: string[] | null) => void;
    onToggle: (e: string, selected: boolean, pinned: boolean) => void; extra?: React.ReactNode }) {
  const chips = (sel?.scores ?? []).filter((s) => s.selected || s.pinned || s.score > 0.005).slice(0, 12);
  return (
    <div className="panel flex h-full flex-nowrap items-center gap-1.5 overflow-x-auto whitespace-nowrap px-2 text-[12.5px]">
      <span className="mr-1 text-muted">Expiries</span>
      {!sel && <span className="text-muted">scoring…</span>}
      {chips.map((s) => (
        <button key={s.expiry} onClick={() => onToggle(s.expiry, s.selected, s.pinned)}
          title={`score ${s.score.toFixed(3)} · vol ${(s.vol_share * 100).toFixed(1)}% · OI ${(s.oi_share * 100).toFixed(1)}% · ΔOI ${(s.doi_share * 100).toFixed(1)}%`
            + `${s.events.length ? ` · events: ${s.events.join("; ")}` : ""}\n${s.selected ? "click to unpin / exclude" : "click to pin"}`}
          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${s.selected ? "border-accent bg-accent/15 text-ink" : "border-line text-muted"} ${s.excluded ? "line-through opacity-60" : ""}`}>
          {s.pinned && <Pin className="h-3 w-3" aria-label="pinned" />}
          <b>{shortExp(s.expiry)}</b>
          <span className="num">{s.score.toFixed(2)}</span>
          {s.reasons.includes("nearest") && <span className="text-[10px] text-muted">N</span>}
          {s.reasons.includes("monthly") && <span className="text-[10px] text-muted">M</span>}
          {s.event_bonus > 0 && <span className="text-[10px] text-[#f59e0b]" aria-label="event">★</span>}
        </button>
      ))}
      <span className="mx-1 h-4 w-px bg-line" />
      <span className="text-muted">Show</span>
      <button onClick={() => setFilter(null)} className={`rounded-full px-2 py-0.5 ${filter === null ? "bg-accent text-white" : "raised"}`}>All</button>
      {(sel?.selected ?? []).map((e) => {
        const on = filter?.includes(e) ?? false;
        return (
          <button key={e} aria-pressed={on} className={`rounded-full px-2 py-0.5 ${on ? "bg-accent text-white" : "raised"}`}
            onClick={() => { const cur = filter ?? []; const nx = on ? cur.filter((x) => x !== e) : [...cur, e]; setFilter(nx.length ? nx : null); }}>
            {shortExp(e)}
          </button>
        );
      })}
      {extra && <><span className="mx-1 h-4 w-px shrink-0 bg-line" />{extra}</>}
    </div>
  );
}

function ReplayBar({ market, info, onStarted }: { market: string; info: ReplayInfo | null; onStarted: () => void }) {
  const dates = useQuery({ queryKey: ["of-replay-dates"], queryFn: () => api<Record<string, string[]>>("/api/orderflow/replay/dates") });
  const list = dates.data?.[market] ?? [];
  const [day, setDay] = useState<string>("");
  const [speed, setSpeed] = useState("5");
  const [seek, setSeek] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { if (!day && list.length) setDay(list[list.length - 1]); }, [list, day]);
  const ctl = (body: object) => api("/api/orderflow/replay/control", { method: "POST", body: JSON.stringify(body) }).catch((e) => setErr(e.message));
  const start = () => api("/api/orderflow/replay/start", { method: "POST", body: JSON.stringify({ market, date: day, speed: Number(speed) }) })
    .then(() => { setErr(null); onStarted(); }).catch((e) => setErr(e.message));
  const running = info && info.date === day;
  return (
    <div className="panel flex h-full flex-nowrap items-center gap-2 overflow-x-auto whitespace-nowrap px-2 text-[13px]">
      <span className="text-muted">Replay</span>
      <select className="field h-[30px]" value={day} onChange={(e) => setDay(e.target.value)} aria-label="Replay date">
        {list.length ? list.map((d) => <option key={d}>{d}</option>) : <option value="">no recordings yet</option>}
      </select>
      <Segmented label="Speed" value={speed} onChange={(v) => { setSpeed(v); if (running) ctl({ op: "speed", speed: Number(v) }); }}
        options={[{ value: "1", label: "1x" }, { value: "5", label: "5x" }, { value: "20", label: "20x" }, { value: "0", label: "max" }]} />
      {!running
        ? <button className="btn h-[30px]" disabled={!day} onClick={start}><Play className="h-4 w-4" /> Start</button>
        : <>
          <button className="raised grid h-[30px] w-[30px] place-items-center" aria-label={info!.paused ? "Resume" : "Pause"}
            onClick={() => ctl({ op: info!.paused ? "resume" : "pause" })}>{info!.paused ? <Play className="h-4 w-4" /> : <Pause className="h-4 w-4" />}</button>
          <button className="raised grid h-[30px] w-[30px] place-items-center" aria-label="Stop" onClick={() => ctl({ op: "pause" })}><Square className="h-4 w-4" /></button>
          <input type="range" className="min-w-[200px] flex-1" aria-label="Seek" min={info!.first_ms ?? 0} max={info!.last_ms ?? 0}
            value={seek ?? info!.position_ms ?? info!.first_ms ?? 0} onChange={(e) => setSeek(Number(e.target.value))}
            onPointerUp={() => { if (seek !== null) { ctl({ op: "seek", to_ms: seek }); setSeek(null); } }}
            onKeyUp={() => { if (seek !== null) { ctl({ op: "seek", to_ms: seek }); setSeek(null); } }} />
          <span className="num text-muted">{fmtTs(seek ?? info!.position_ms)}{info!.done ? " · done" : ""}</span>
        </>}
      {err && <span className="text-down">{err}</span>}
    </div>
  );
}

function LiveBadge({ state, conn, mode }: { state: string; conn: SockState; mode: string }) {
  const live = conn === "open" && state === "LIVE";
  const label = conn !== "open" ? (conn === "connecting" ? "Connecting" : "Offline") : mode === "replay" ? "Replay"
    : state === "MARKET_CLOSED" ? "Closed" : state === "STALE" ? "Stale" : live ? "Live" : state || "—";
  const color = live ? "#10b981" : mode === "replay" ? "#60a5fa" : conn === "open" && state !== "STALE" ? "#f59e0b" : "#e11d48";
  return (
    <div className="pointer-events-none absolute left-2 top-2 z-10 flex items-center gap-1.5 rounded-full border border-white/10 bg-[#0b1220]/85 px-2.5 py-1 text-[11.5px] font-semibold uppercase tracking-wide text-white"
      role="status" aria-label={`Data: ${label}`}>
      <span className="relative flex h-2 w-2">
        {live && <span className="absolute inline-flex h-full w-full animate-ping rounded-full opacity-75" style={{ background: color }} />}
        <span className="relative inline-flex h-2 w-2 rounded-full" style={{ background: color }} />
      </span>
      {label}
    </div>
  );
}

function Legend({ cfg }: { cfg: OfConfig }) {
  const c = cfg.ui.colors;
  const sw = (color: string) => <i className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: color }} />;
  return (
    <div className="pointer-events-none absolute left-[92px] top-[9px] z-10 flex flex-wrap gap-3 text-[11.5px] text-muted">
      <span className="flex items-center gap-1">{sw(c.resistance)} Resistance (CE ask + PE bid)</span>
      <span className="flex items-center gap-1">{sw(c.support)} Support (CE bid + PE ask)</span>
      <span className="flex items-center gap-1">{sw(c.bullish)}{sw(c.bearish)} Volume profile (buy | sell)</span>
    </div>
  );
}
