// Options Order-Flow Chart page (docs/SPEC.md "UI REQUIREMENTS"): /orderflow (NSE / BSE / MCX via Nubra).
// React renders the controls and the top bar (refreshed <= 4x/s from OrderFlowState); the chart itself
// is driven by OrderFlowChart's requestAnimationFrame loop.
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ChevronDown, History, Maximize2, Moon, Pin, Plus, SlidersHorizontal, Sun, X } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ErrorState, Segmented, Skeleton } from "../components/ui";
import { api, qs, useConfig } from "../lib/api";
import { type Clock, hms, PriceChange, useReplay } from "../replay/replay";
import { type SRCurrent, useSR } from "../lib/sr";
import { DEFAULT_LINES, DELTA_DAYS, deltaBoxes, type DeltaBoxDays, type DeltaBoxes, EXPIRY_STEPS, expiryLines, LINE_GROUPS, type ShownLines, shownOnly, srLines } from "../orderflow/srLines";
import { DayLine, type Point } from "../components/chart/DayLine";
import { compactIndian } from "../lib/format";
import { applyTheme, usePrefs, useView } from "../lib/store";
import { OrderFlowChart } from "../orderflow/OrderFlowChart";
import { OrderFlowSocket, type SockState } from "../orderflow/socket";
import { compact, OrderFlowState } from "../orderflow/state";
import { ExpirySelect, saveFeed, StrikesSelect } from "../orderflow/FeedControls";
import type { VpMode } from "../orderflow/analytics";
import type { CandleProfile, ChartCandle, DayTotals, FeedChoice, OfConfig, Selection, ServerMsg, Stats, Status } from "../orderflow/types";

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

const TF_MS: Record<string, number> = { "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000 };     // historical view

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

/** Any instrument can be opened; only the one on screen is loaded. */
export default function OrderFlowPage() {
  const [params, setParams] = useSearchParams();
  const cfg = useConfig();
  const ready = useQuery({ queryKey: ["of-ready"], queryFn: () => api<any>("/api/orderflow/indices").then((r) => r.markets?.india ?? {}),
    refetchInterval: (q) => (q.state.data?.state === "ready" ? false : 3_000) });
  if (cfg.isError) return <ErrorState error={cfg.error} onRetry={() => cfg.refetch()} />;
  if (!cfg.data || ready.data?.state !== "ready") return (
    <><Skeleton rows={8} /><p role="status" className="mt-3 text-center text-[13px] text-muted">{ready.data?.error ?? "Waiting for the Nubra login…"}</p></>
  );
  const symbols: string[] = [...new Set<string>([...cfg.data.indices, ...cfg.data.commodities, ...cfg.data.stocks])];
  const asked = params.get("s")?.toUpperCase() ?? null;
  const listed = asked !== null && symbols.includes(asked);
  return <Desk symbol={listed ? asked : "NIFTY"} symbols={symbols} onPick={(s) => setParams({ s })}
    pinFromChain={listed ? params.get("e") : null} strikeParam={listed ? params.get("k") : null}
    missing={asked !== null && !listed ? asked : null} />;
}

export function Desk({ symbol, symbols, onPick, pinFromChain, strikeParam, missing }:
  { symbol: string; symbols: string[]; onPick: (s: string) => void; pinFromChain: string | null; strikeParam: string | null; missing: string | null }) {
  const mode = "live" as const;
  const rp = useReplay();                  // historical view: no feed, everything comes from /api/replay
  const [tf, setTf] = useState("5m");
  const [ladderWanted, setLadderOn] = useState(true);
  const ladderOn = ladderWanted && !rp;     // Nubra keeps no past order-book quantities
  const [filter, setFilter] = useState<string[] | null>(null);
  const [conn, setConn] = useState<SockState>("connecting");
  const [wsError, setWsError] = useState<string | null>(null);
  const [candleErr, setCandleErr] = useState<unknown>(null);
  const [reload, setReload] = useState(0);
  const phone = usePhone();
  const [vpOn, setVpOn] = useState(true);
  const [vpMode, setVpMode] = useState<VpMode>("total");
  const [deltaOn, setDeltaOn] = useState(true);
  const savedLines = usePrefs((p) => p.chartLines);
  const shown: ShownLines = useMemo(() => ({ ...DEFAULT_LINES, ...savedLines }), [savedLines]);
  const srOn = shown.levels || shown.expected || shown.weak || shown.second;
  const [linesOpen, setLinesOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  // full view: only the chart (and the playback bar of the historical view), without menus
  const { full, setFull } = useView();
  const toggleFull = () => {
    setFull(!full);
    try {
      if (!full) document.documentElement.requestFullscreen?.().catch(() => undefined);
      else if (document.fullscreenElement) document.exitFullscreen?.().catch(() => undefined);
    } catch { /* not available on iPhone: hiding everything else is enough */ }
  };
  useEffect(() => {
    const onFs = () => { if (!document.fullscreenElement) useView.getState().setFull(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") useView.getState().setFull(false); };
    document.addEventListener("fullscreenchange", onFs);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("fullscreenchange", onFs); window.removeEventListener("keydown", onKey);
      useView.getState().setFull(false);
      if (document.fullscreenElement) document.exitFullscreen?.().catch(() => undefined);
    };
  }, []);
  const theme = usePrefs((p) => p.theme);
  const setPrefs = usePrefs((p) => p.set);
  const cfg = useQuery({ queryKey: ["of-config"], queryFn: () => api<OfConfig>("/api/orderflow/config"), staleTime: Infinity });
  const indices = useQuery({ queryKey: ["of-indices"], queryFn: () => api("/api/orderflow/indices"),
    refetchInterval: (q) => (Object.values((q.state.data as any)?.markets ?? {}).some((m: any) => m.state === "starting") ? 3000 : 60_000) });
  const market = "india";
  const st = useMemo(() => new OrderFlowState(cfg.data?.ui.ladder_flash_ms, cfg.data?.ui.ladder_fade_ms),
    // a fresh state per chart
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [symbol, cfg.data]);
  const sock = useRef<OrderFlowSocket | null>(null);
  const sum = useSummary(st);
  useLayoutEffect(() => {                   // before the chart reads its colours. spec: dark by default (config ui.theme) unless the user chose a theme
    if (theme !== "system" || !cfg.data) return;
    applyTheme(cfg.data.ui.theme);
    return () => applyTheme("system");
  }, [theme, cfg.data]);

  // ---- websocket
  useEffect(() => {
    if (!cfg.data || rp) return;
    setWsError(null);
    let failed = false;
    const s = new OrderFlowSocket(symbol, mode, tf, (m: ServerMsg) => {
      if (m.type === "snapshot") {
        st.applySnapshot(m);
        if (failed) { failed = false; setWsError(null); setReload((x) => x + 1); }      // e.g. the server was still starting
      }
      else if (m.type === "diff") st.applyDiff(m);
      else if (m.type === "status") st.applyStatus(m);
      else if (m.type === "selection") st.applySelection(m.selection);
      else if (m.type === "error") { failed = true; setWsError(m.error); }
    }, setConn);
    s.connect();
    sock.current = s;
    return () => { s.close(); sock.current = null; };
    // tf changes go through setTf below, not a reconnect
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [st, cfg.data]);

  // ---- candles (history + footprint) for the timeframe
  useEffect(() => {
    if (!cfg.data || rp) return;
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

  // ---- historical view: the whole session once, then only the moment shown
  const day = useQuery({ queryKey: ["replay-flow", rp?.key, tf], enabled: !!rp, staleTime: Infinity,
    queryFn: () => api<{ bucket: number; candles: ChartCandle[]; profiles: CandleProfile[] }>(`${rp!.api}/flow?${rp!.q({ tf })}`) });
  const past = useQuery({ queryKey: ["replay-at", rp?.key, tf, rp?.t], enabled: !!rp, placeholderData: (prev) => prev,
    queryFn: () => api<Clock & { candle: ChartCandle | null; profile: CandleProfile | null; stats: Stats; sr: SRCurrent | null }>(`${rp!.api}/flow/at?${rp!.q({ tf })}`)
      .then((r) => ({ ...r, tf })) });
  const setClock = rp?.setClock;
  useEffect(() => {
    const d = day.data, a = past.data;
    if (!setClock || !a) return;
    setClock(a);
    if (!d || a.tf !== tf) return;
    const step = TF_MS[tf] ?? 60_000, now = a.t - (a.t % step);
    st.applyReplay([...d.candles.filter((c) => c.t < now), ...(a.candle ? [a.candle] : [])],
      [...d.profiles.filter((p) => p.t < now), ...(a.profile ? [a.profile] : [])], a.stats, d.bucket);
  }, [day.data, past.data, setClock, st, tf]);

  // ---- arriving from the option chain: that expiry starts pinned
  const pinned = useRef(false);
  useEffect(() => {
    if (rp || !pinFromChain || pinned.current || mode !== "live") return;
    pinned.current = true;
    api(`/api/orderflow/expiries/${encodeURIComponent(symbol)}/pin`, { method: "POST", body: JSON.stringify({ expiry: pinFromChain }) })
      .then((sel) => st.applySelection(sel)).catch(() => undefined);
  }, [pinFromChain, symbol, mode, st]);

  useEffect(() => { sock.current?.send({ op: "expiries", list: filter }); }, [filter]);
  useEffect(() => { setFilter(null); }, [symbol]);
  useEffect(() => {                         // the filter may only name expiries that are still followed
    const sel = sum.selection?.selected;
    if (sel && filter?.some((e) => !sel.includes(e))) setFilter(null);
  }, [sum.selection, filter]);
  const [feedBusy, setFeedBusy] = useState(false);
  const [feedErr, setFeedErr] = useState<string | null>(null);
  useEffect(() => setFeedErr(null), [symbol]);
  const changeFeed = async (c: Partial<FeedChoice>) => {
    if (rp) return rp.set({ ...(c.expiry ? { e: c.expiry } : {}), ...(c.strikes ? { n: String(c.strikes) } : {}) });
    setFeedBusy(true); setFeedErr(null);
    try {
      const r = await saveFeed({ symbol, ...c });
      if (r.selection) st.applySelection(r.selection);
      setReload((x) => x + 1);
    } catch (e) {
      setFeedErr(e instanceof Error ? e.message : "Could not change the expiry or strikes.");
    } finally { setFeedBusy(false); }
  };

  // the option chain's support / resistance for the (first) followed expiry
  const basis = usePrefs((p) => p.basis);
  const weaknessBase = usePrefs((p) => p.weaknessBase);
  const srRise = usePrefs((p) => p.srRise);
  const srExpiry = filter?.[0] ?? sum.selection?.selected[0] ?? "";
  const sr = useSR(symbol, srExpiry, basis, srOn && !!srExpiry && !rp);
  const levels = rp ? past.data?.sr : sr.data;
  const lines = useMemo(() => (srOn ? shownOnly(srLines(levels, weaknessBase, srRise), shown) : []), [srOn, shown, levels, weaknessBase, srRise]);
  const lastExpiry = useQuery({ queryKey: ["last-expiry", rp?.source, symbol, rp?.info.date], enabled: shown.expiry && !!symbol, staleTime: 600_000, refetchInterval: rp ? false : 900_000, retry: 1,
    queryFn: () => api<{ expiry: string; close: number }>(`${rp?.source === "truedata" ? "/api/tdreplay" : "/api"}/last-expiry?${qs({ symbol, date: rp?.info.date })}`) });
  const around = useMemo(() => (shown.expiry ? expiryLines(lastExpiry.data?.close) : []), [shown.expiry, lastExpiry.data?.close]);
  // custom delta boxes: live every 30 s; in the historical view once a minute of the chosen time (they need the previous close)
  const boxMinute = rp ? rp.t - (rp.t % 60_000) : 0;
  const boxQ = useQuery({ queryKey: ["delta-boxes", rp?.key, symbol, boxMinute], enabled: shown.delta && !!symbol, placeholderData: (prev) => prev, retry: 1,
    refetchInterval: (q) => (q.state.data?.state === "running" ? 2000 : rp ? false : 30_000),
    queryFn: () => api<DeltaBoxes>(rp ? `${rp.api}/delta-boxes?${rp.q({ t: boxMinute })}` : `/api/delta-boxes?${qs({ symbol })}`) });
  const deltaDays = usePrefs((p) => p.deltaDays);
  const chartDay = rp?.info.date ?? new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  const daysQ = useQuery({ queryKey: ["delta-box-days", rp?.source, symbol, chartDay, deltaDays], enabled: shown.delta && !!symbol, staleTime: 600_000, retry: 1,
    queryFn: () => api<DeltaBoxDays>(rp ? `${rp.api}/delta-boxes/days?${qs({ symbol, date: chartDay, n: deltaDays })}` : `/api/delta-boxes/days?${qs({ symbol, n: deltaDays })}`) });
  const boxes = useMemo(() => (shown.delta ? deltaBoxes(boxQ.data, daysQ.data, chartDay) : []), [shown.delta, boxQ.data, daysQ.data, chartDay]);
  const expirySince = lastExpiry.data?.expiry ? Date.parse(`${lastExpiry.data.expiry}T15:30:00+05:30`) : null;   // the lines start after it

  const bf = sum.status?.backfill ?? null;
  const bfSeq = bf?.seq ?? 0;
  const [line, setLine] = useState<"delta" | "revenue" | null>(null);      // the day line opened from the day bar
  useEffect(() => { if (bfSeq > 0) setReload((x) => x + 1); }, [bfSeq]);      // the session's history has arrived

  const marketInfo = (indices.data as any)?.markets?.[market];

  if (cfg.error) return <ErrorState error={cfg.error} onRetry={() => cfg.refetch()} />;
  if (!cfg.data) return <Skeleton rows={8} />;
  const tfs = rp ? cfg.data.timeframes : cfg.data.chart_timeframes ?? cfg.data.timeframes;
  const selection: Selection | null = rp ? { selected: [rp.info.expiry], choice: rp.info.choice, expiries: rp.info.expiries, scores: [],
    strikes: rp.info.strikes === "all" ? "all" : Number(rp.info.strikes) } : sum.selection;
  const pastError = (past.error ?? day.error) as Error | null;
  const stats = sum.stats, status = sum.status;
  const mapping = stats?.mapping_mode ?? cfg.data.mapping_mode;
  const toggleExpiry = async (e: string, selected: boolean, isPinned: boolean) => {
    const op = selected || isPinned ? "unpin" : "pin";
    const sel = await api<Selection>(`/api/orderflow/expiries/${encodeURIComponent(symbol)}/${op}`, { method: "POST", body: JSON.stringify({ expiry: e }) });
    st.applySelection(sel);
  };

  return (
    <div className={full ? "flex h-[calc(100dvh-8px)] flex-col gap-2 pt-2" : "flex min-h-[calc(100dvh-24px)] flex-col gap-2 pt-2 md:h-[calc(100dvh-16px)] md:min-h-0"}>
      {rp && <div className="-mb-2 shrink-0">{rp.bar}</div>}
      {!full && <>
      {/* ---- controls */}
      <div className={phone ? "flex shrink-0 flex-col gap-2" : "panel flex shrink-0 flex-nowrap items-center gap-2 overflow-x-auto p-2"}>
      <div className={phone ? "panel flex items-center gap-2 p-2" : "contents"}>
        <Link to={rp ? rp.to("chain") : `/chain?${qs({ s: symbol, e: pinFromChain })}`} className="raised inline-flex h-[34px] items-center gap-1 px-2.5 text-[13px] text-muted hover:text-ink">
          <ArrowLeft className="h-4 w-4" aria-hidden /><span className="hidden md:inline">Chain</span>
        </Link>
        <SessionTabs value={symbol} symbols={symbols} onPick={onPick} phone={phone} />
        {phone && <TfSelect value={tf} onChange={setTf} options={tfs} />}
        {phone && (
          <button className={`raised ml-auto grid h-[34px] w-[34px] shrink-0 place-items-center ${moreOpen ? "text-accent" : "text-muted"}`}
            aria-label="More controls" aria-expanded={moreOpen} onClick={() => setMoreOpen(!moreOpen)}><SlidersHorizontal className="h-4 w-4" /></button>
        )}
      </div>
      
      {(!phone || moreOpen) && (
      <div className={phone ? "panel flex shrink-0 flex-wrap items-center gap-2 p-2" : "contents"}>
        {!phone && <TfSelect value={tf} onChange={setTf} options={tfs} />}
        {!rp && <Segmented label="Mapping" value={mapping} onChange={(m) => sock.current?.send({ op: "mapping", mode: m })}
          options={[{ value: "implied", label: "Implied" }, { value: "strike", label: "Strike" }]} />}
        {!rp && <Toggle on={ladderOn} set={setLadderOn} label="Ladder" />}
        <Toggle on={vpOn} set={setVpOn} label="VP" />
        {vpOn && <Segmented label="Volume profile bars" value={vpMode} onChange={(m) => setVpMode(m as VpMode)}
          options={[{ value: "total", label: "Total vol" }, { value: "delta", label: "Delta" }]} />}
        <button type="button" aria-expanded={linesOpen} onClick={() => setLinesOpen(!linesOpen)} title="Choose the lines on the chart" data-testid="lines-button"
          className={`inline-flex h-[34px] shrink-0 items-center gap-1 whitespace-nowrap rounded-md px-2.5 text-[13px] font-semibold ${linesOpen ? "bg-accent text-white" : "bg-accent/15 text-accent"}`}>
          Lines <span className="num">{LINE_GROUPS.filter((g) => shown[g.id]).length}/{LINE_GROUPS.length}</span> <ChevronDown className={`h-4 w-4 ${linesOpen ? "rotate-180" : ""}`} aria-hidden /></button>
        <Toggle on={deltaOn} set={setDeltaOn} label="Δ pane" />
        <button type="button" onClick={toggleFull} aria-label="Full chart view" title="Full view"
          className="raised grid h-[34px] w-[34px] shrink-0 place-items-center text-muted hover:text-ink"><Maximize2 className="h-4 w-4" aria-hidden /></button>
        {!rp && <a href={`/history/orderflow?${qs({ s: symbol })}`} target="_blank" rel="noopener" title="Replay a past session in a new tab"
          className="raised inline-flex h-[34px] shrink-0 items-center gap-1.5 px-2.5 text-[13px] font-semibold text-muted hover:text-ink">
          <History className="h-4 w-4" aria-hidden /> Historical
        </a>}
        <button className="raised ml-auto grid h-[34px] w-[34px] shrink-0 place-items-center text-muted hover:text-ink" aria-label="Toggle theme"
          onClick={() => { const t = theme === "light" ? "dark" : "light"; setPrefs({ theme: t }); applyTheme(t); }}>
          {theme === "light" ? <Moon className="h-4 w-4" /> : <Sun className="h-4 w-4" />}
        </button>
      </div>
      )}
      </div>
      {linesOpen && <LinesBar shown={shown} set={(x) => setPrefs({ chartLines: { ...shown, ...x } })} expiry={lastExpiry.data ?? null} error={lastExpiry.error as Error | null} loading={lastExpiry.isLoading}
        days={deltaDays} setDays={(n) => setPrefs({ deltaDays: n })} boxDays={daysQ.data?.days.length ?? null} boxLoading={daysQ.isFetching} />}

      {missing && (
        <p role="status" className="shrink-0 px-1 text-[12.5px] text-muted">
          {missing} has no order-flow chart, so {symbol} is shown.
        </p>
      )}
      {/* ---- top bar */}
      {!rp && <TopBar stats={stats} status={status} state={sum.state} snapshotTs={sum.snapshotTs} conn={conn} rtt={sock.current?.rttMs ?? null} phone={phone} />}
      {rp && <div className="panel flex shrink-0 flex-wrap items-center gap-x-4 px-3 py-2 text-[14px]">
        <span>{symbol} <b className="num text-[16px]">{stats?.spot?.toLocaleString("en-IN", { minimumFractionDigits: 2 }) ?? "—"}</b></span>
        <PriceChange chg={stats?.chg} pct={stats?.chg_pct} />
        {pastError ? <span className="ml-auto text-[12.5px] text-down" role="alert">{pastError.message}</span>
          : <span className="ml-auto text-[12.5px] text-muted">At {hms(rp.t)} · no ladder: Nubra keeps no past order-book quantities</span>}
      </div>}
      <DayBar day={stats?.day ?? null} loading={bf?.state === "running"} onOpen={setLine} />
      {line && (
        <DayLine key={line} onClose={() => setLine(null)} refreshMs={rp ? false : 30_000} fmt={line === "delta" ? (v) => `${v > 0 ? "+" : ""}${compact(v)}` : rupees}
          title={`${line === "delta" ? "Delta" : "Revenue"} of the day · ${symbol}`}
          hint={line === "delta" ? "Buy − sell since the open (lots × |delta|), for the chart's expiry and strikes." : "Premium bought − premium sold since the open, for the chart's expiry and strikes."}
          id={["flow", line, symbol, filter?.join(",") ?? "", bfSeq, rp?.key, rp?.t]}
          live={rp || !stats?.day || sum.state !== "LIVE" ? null : { t: Date.now(), v: line === "delta" ? stats.day.delta : stats.day.buy_val - stats.day.sell_val }}
          load={() => api<{ points: [number, number, number][] }>(rp ? `${rp.api}/flow-line?${rp.q()}` : `/api/orderflow/day-line/${encodeURIComponent(symbol)}?${qs({ expiries: filter?.join(",") })}`)
            .then((x) => ({ points: x.points.map((p): Point => [p[0], line === "delta" ? p[1] : p[2]]) }))} />
      )}

      {/* ---- one fixed-height row (no layout shift): expiry, strikes, filter */}
      <div className="h-[42px] shrink-0">
        <ExpiryBar smart={!rp} sel={selection} filter={filter} setFilter={setFilter} onToggle={toggleExpiry}
          onFeed={changeFeed} busy={feedBusy} error={feedErr} subs={sum.status?.subscriptions} backfill={bf} />
      </div>

      </>}

      {/* ---- chart + candle profile panel (notices overlay the chart, so they never move the layout) */}
      <div className={`flex gap-2 ${full ? "min-h-0 flex-1" : phone ? "flex-col" : "min-h-[380px] flex-1"}`}>
      <div className={`panel relative min-w-0 flex-1 overflow-hidden p-1 dark:border-[#1e2738] dark:bg-[#070b14] ${phone && !full ? "h-[64dvh] flex-none" : ""}`}>
        {(wsError || candleErr || (marketInfo && marketInfo.state !== "ready" && mode === "live")) && (
          <div className="absolute left-1/2 top-10 z-10 -translate-x-1/2 rounded-lg border border-line bg-surface px-3 py-1.5 text-[13px] shadow"
            role={wsError || candleErr ? "alert" : "status"}>
            <span className={wsError || candleErr ? "text-down" : "text-muted"}>
              {wsError ?? (candleErr as Error | null)?.message
                ?? `India order flow: ${marketInfo?.state}${marketInfo?.error ? ` – ${marketInfo.error}` : "…"}`}
            </span>
          </div>
        )}
        <OrderFlowChart st={st} cfg={cfg.data} symbol={symbol} mode={mode} expiries={filter} tf={tf} srLines={lines} expiryLines={around} expirySince={expirySince} deltaBoxes={boxes} clock={rp ? rp.t : sum.state === "LIVE" ? "live" : null} full={full} onFull={toggleFull}
          toggles={{ ladder: ladderOn, book: shown.book, footprint: true, highlightStrike: strikeParam ? Number(strikeParam) : null,
            vp: vpOn, vpMode, zones: false, dpoc: false, delta: deltaOn }} />
        <LiveBadge state={rp ? "REPLAY" : sum.state} conn={rp ? "open" : conn} />
        {!phone && <Legend cfg={cfg.data} vpMode={vpMode} />}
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

const GROUP_COLOUR: Record<string, string[]> = { levels: ["#16a34a", "#dc2626"], expected: ["#86efac", "#fca5a5"], weak: ["#fbbf24"], second: ["#94a3b8"], book: ["#0ea5e9", "#8b5cf6"], expiry: ["#e879f9"], delta: ["#16a34a", "#dc2626"] };

/** Add or remove each kind of line on the chart. */
function LinesBar({ shown, set, expiry, error, loading, days, setDays, boxDays, boxLoading }:
  { shown: ShownLines; set: (x: Partial<ShownLines>) => void; expiry: { expiry: string; close: number } | null; error: Error | null; loading: boolean;
    days: number; setDays: (n: number) => void; boxDays: number | null; boxLoading: boolean }) {
  const any = LINE_GROUPS.some((g) => shown[g.id]);
  return (
    <div className="panel flex shrink-0 flex-wrap items-center gap-2 p-2" role="group" aria-label="Lines on the chart" data-testid="lines-bar">
      {LINE_GROUPS.map((g) => {
        const on = shown[g.id];
        return (
          <button key={g.id} type="button" aria-pressed={on} onClick={() => set({ [g.id]: !on })} data-testid={`line-${g.id}`} title={on ? "Remove from the chart" : "Add to the chart"}
            className={`inline-flex h-[34px] items-center gap-1.5 whitespace-nowrap rounded-md border px-2.5 text-[13px] font-semibold ${on ? "border-accent bg-accent/15 text-ink" : "border-line text-muted"}`}>
            <span className="flex gap-0.5" aria-hidden>{GROUP_COLOUR[g.id].map((c) => <i key={c} className="h-3 w-1.5 rounded-sm" style={{ background: c, opacity: on ? 1 : 0.4 }} />)}</span>
            {g.name}{on ? <X className="h-3.5 w-3.5" aria-hidden /> : <Plus className="h-3.5 w-3.5" aria-hidden />}
          </button>
        );
      })}
      <button type="button" className="h-[34px] px-2 text-[13px] text-accent hover:underline" onClick={() => set(Object.fromEntries(LINE_GROUPS.map((g) => [g.id, !any])))}>{any ? "Remove all" : "Add all"}</button>
      {shown.delta && <label className="text-[12.5px] text-muted">Delta boxes for
        <select className="field ml-1.5 h-[30px] !py-0" value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Delta boxes for the last days">
          {DELTA_DAYS.map((n) => <option key={n} value={n}>{n === 125 ? "6 months" : `${n} days`}</option>)}</select>
        <span className="ml-1.5">{boxLoading ? "loading\u2026" : boxDays !== null ? `${boxDays} past days with boxes + today` : ""}</span></label>}
      {shown.expiry && (error ? <span role="alert" className="text-[12.5px] text-down">Last expiry: {error.message}</span>
        : <span role="status" className="text-[12.5px] text-muted">{loading || !expiry ? "Loading the last expiry\u2026"
          : <>Last expiry {shortExp(expiry.expiry)} official close <b className="num text-ink">{expiry.close.toLocaleString("en-IN", { minimumFractionDigits: 2 })}</b> · lines at ±{EXPIRY_STEPS.join(", ")}</>}</span>)}
    </div>
  );
}

function Toggle({ on, set, label, title }: { on: boolean; set: (v: boolean) => void; label: string; title?: string }) {
  return (
    <button type="button" aria-pressed={on} title={title} onClick={() => set(!on)}
      className={`h-[34px] shrink-0 whitespace-nowrap rounded-md px-2.5 text-[13px] font-semibold ${on ? "bg-accent/15 text-accent" : "raised text-muted line-through decoration-1"}`}>
      {label}
    </button>
  );
}

function SessionTabs({ value, symbols, onPick, phone }: { value: string; symbols: string[]; onPick: (s: string) => void; phone: boolean }) {
  if (phone || symbols.length > 6) return (
    <select className="field h-[34px] min-w-0 shrink-0 font-semibold" value={value} aria-label="Instrument" onChange={(e) => onPick(e.target.value)}>
      {symbols.map((s) => <option key={s}>{s}</option>)}
    </select>
  );
  return (
    <div className="flex shrink-0 gap-1" role="group" aria-label="Instrument">
      {symbols.map((s) => (
        <button key={s} type="button" aria-pressed={s === value} onClick={() => onPick(s)}
          className={`h-[34px] rounded-md px-2.5 text-[13px] font-semibold ${s === value ? "bg-accent text-white" : "raised text-muted hover:text-ink"}`}>{s}</button>
      ))}
    </div>
  );
}

const rupees = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}₹${compactIndian(Math.abs(v))}`;

/** The whole session's buying and selling for the followed expiries and strikes: history plus live trades. */
function DayBar({ day, loading, onOpen }: { day: DayTotals | null; loading: boolean; onOpen: (line: "delta" | "revenue") => void }) {
  const revenue = day ? day.buy_val - day.sell_val : 0;
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  const tot = day ? day.buy + day.sell : 0;
  const share = tot ? (day!.buy / tot) * 100 : 50;
  const up = (day?.delta ?? 0) >= 0;
  const side = (label: string, v: number | undefined, rs: number | undefined, tone: string) => (
    <span className="whitespace-nowrap" title="lots × |delta| · traded premium">
      <span className={`mr-1.5 text-[11px] font-bold uppercase ${tone}`}>{label}</span>
      <b className={`num text-[17px] ${tone}`}>{day ? compact(v!) : "—"}</b>
      {day && <span className="num ml-1.5 text-[12px] text-muted">₹{compactIndian(rs)}</span>}
    </span>
  );
  return (
    <section aria-label="Delta of the day" className="panel flex shrink-0 flex-wrap items-center gap-x-5 gap-y-1 px-3 py-2">
      <span className="text-[13px] font-semibold">{!day || day.date === today ? "Today" : shortExp(day.date)}
        {loading && <span className="ml-1.5 text-[11.5px] font-normal text-muted" role="status">loading history…</span>}</span>
      <button type="button" disabled={!day} onClick={() => onOpen("delta")} className="whitespace-nowrap rounded-md enabled:cursor-pointer enabled:hover:bg-raised" data-testid="day-delta"
        title="Delta = buy − sell, lots × |delta|. Click for the line of the day">
        <span className="mr-1.5 text-[12px] text-muted underline decoration-dotted underline-offset-2">Delta</span>
        <b className={`num text-[20px] ${!day ? "text-muted" : up ? "text-up" : "text-down"}`}>{day ? `${up ? "+" : ""}${compact(day.delta)}` : "—"}</b>
      </button>
      <button type="button" disabled={!day} onClick={() => onOpen("revenue")} className="whitespace-nowrap rounded-md enabled:cursor-pointer enabled:hover:bg-raised" data-testid="day-revenue"
        title="Market revenue = premium bought − premium sold. Click for the line of the day">
        <span className="mr-1.5 text-[12px] text-muted underline decoration-dotted underline-offset-2">Revenue</span>
        <b className={`num text-[17px] ${!day ? "text-muted" : revenue >= 0 ? "text-up" : "text-down"}`}>{day ? rupees(revenue) : "—"}</b>
      </button>
      {side("Buy", day?.buy, day?.buy_val, "text-up")}
      <span className="flex h-2 min-w-[80px] flex-1 overflow-hidden rounded-full bg-raised" role="img"
        aria-label={tot ? `${share.toFixed(0)}% buying` : "No trades yet"}>
        {tot > 0 && <><i className="h-full bg-up" style={{ width: `${share}%` }} /><i className="h-full bg-down" style={{ width: `${100 - share}%` }} /></>}
      </span>
      {side("Sell", day?.sell, day?.sell_val, "text-down")}
    </section>
  );
}

function TopBar({ stats, status, state, snapshotTs, conn, rtt, phone }:
  { stats: Stats | null; status: Status | null; state: string; snapshotTs: number | null; conn: SockState; rtt: number | null; phone: boolean }) {
  const sup = stats?.support_dq ?? 0, res = stats?.resistance_dq ?? 0;
  const tot = sup + res || 1;
  const live = conn === "open" && (state === "LIVE" || state === "REPLAY");
  if (phone) return (                                   // phone: the three numbers that matter, large and on one line
    <div className="panel flex h-[48px] shrink-0 items-center justify-between gap-3 px-3">
      <span className="text-[12px] text-muted">LTP <b className="num block text-[16px] leading-5 text-ink">{stats?.spot?.toLocaleString("en-IN", { maximumFractionDigits: 2 }) ?? "—"}</b><span className="text-[11px]"><PriceChange chg={stats?.chg} pct={stats?.chg_pct} /></span></span>
      <span className="flex h-2 min-w-0 flex-1 overflow-hidden rounded-full bg-raised" title="support vs resistance on screen">
        <i className="h-full bg-up" style={{ width: `${(sup / tot) * 100}%` }} /><i className="h-full bg-down" style={{ width: `${(res / tot) * 100}%` }} />
      </span>
      {state === "MARKET_CLOSED" && <span className="rounded-full bg-[#f59e0b]/20 px-2 py-0.5 text-[11px] font-semibold text-[#fbbf24]">Closed</span>}
    </div>
  );
  return (
    <div className="panel flex h-[64px] shrink-0 flex-col justify-center gap-1 overflow-hidden px-3 text-[13.5px]">
     <div className="flex flex-nowrap items-center gap-x-5 overflow-x-auto whitespace-nowrap">
      <span>LTP <b className="num text-[15px]">{stats?.spot?.toLocaleString("en-IN", { maximumFractionDigits: 2 }) ?? "—"}</b> <PriceChange chg={stats?.chg} pct={stats?.chg_pct} /></span>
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
     </div>
     <div className="flex h-[22px] flex-nowrap items-center justify-end gap-3 whitespace-nowrap">
        {state === "MARKET_CLOSED" && (
          <span className="rounded-full bg-[#f59e0b]/20 px-2.5 py-0.5 text-[12.5px] font-semibold text-[#b45309] dark:text-[#fbbf24]" role="status">
            Market closed – last session snapshot ({fmtTs(snapshotTs)})
          </span>
        )}
        {state === "STALE" && <span className="rounded-full bg-down/20 px-2.5 py-0.5 text-[12.5px] font-semibold text-down" role="status">Stale data</span>}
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

function ExpiryBar({ smart, sel, filter, setFilter, onToggle, onFeed, busy, error, subs, backfill }:
  { smart: boolean; sel: Selection | null; filter: string[] | null; setFilter: (f: string[] | null) => void;
    onToggle: (e: string, selected: boolean, pinned: boolean) => void;
    onFeed: (c: Partial<FeedChoice>) => void; busy: boolean; error: string | null; subs?: number; backfill: Status["backfill"] }) {
  const chips = (sel?.scores ?? []).filter((s) => s.selected || s.pinned || s.score > 0.005).slice(0, 12);
  return (
    <div className="panel flex h-full flex-nowrap items-center gap-1.5 overflow-x-auto whitespace-nowrap px-2 text-[12.5px]">
      <span className="text-muted">Expiry</span>
      <ExpirySelect smart={smart} className="h-[30px] shrink-0 !py-0 leading-[28px] text-[12.5px]" value={sel?.choice ?? "current"} expiries={sel?.expiries ?? []}
        disabled={!sel || busy} onChange={(expiry) => onFeed({ expiry })} />
      <span className="ml-1 text-muted">Strikes</span>
      <StrikesSelect className="h-[30px] shrink-0 !py-0 leading-[28px] text-[12.5px]" value={sel?.strikes ?? 10} disabled={!sel || busy}
        onChange={(strikes) => onFeed({ strikes })} />
      {(!sel || busy) && <span className="text-muted" role="status">{busy ? "switching…" : "loading…"}</span>}
      {error && <span className="text-down" role="alert">{error}</span>}
      {backfill?.state === "running" && backfill.total > 0 && (
        <span className="text-muted" role="status">Loading session history <b className="num text-ink">{backfill.done}/{backfill.total}</b></span>)}
      {backfill?.state === "error" && <span className="text-down" role="alert" title={backfill.error ?? ""}>Session history not available</span>}
      {subs != null && <span className="num text-muted" title="20-level depth subscriptions of all open order-flow charts">{subs} subs</span>}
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
      {(sel?.selected.length ?? 0) > 1 && <>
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
      </>}
    </div>
  );
}

function LiveBadge({ state, conn }: { state: string; conn: SockState }) {
  const live = conn === "open" && state === "LIVE";
  const label = conn !== "open" ? (conn === "connecting" ? "Connecting" : "Offline")  : state === "MARKET_CLOSED" ? "Closed" : state === "STALE" ? "Stale" : live ? "Live" : state || "—";
  const color = live ? "#10b981" : conn === "open" && state !== "STALE" ? "#f59e0b" : "#e11d48";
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

function Legend({ cfg, vpMode }: { cfg: OfConfig; vpMode: VpMode }) {
  const c = cfg.ui.colors;
  const sw = (color: string) => <i className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: color }} />;
  return (
    <div className="pointer-events-none absolute left-[92px] top-[9px] z-10 flex flex-wrap gap-3 text-[11.5px] text-muted">
      <span className="flex items-center gap-1">{sw(c.resistance)} Resistance (CE ask + PE bid)</span>
      <span className="flex items-center gap-1">{sw(c.support)} Support (CE bid + PE ask)</span>
      <span className="flex items-center gap-1">{sw(c.bullish)}{sw(c.bearish)} {vpMode === "delta" ? "Volume profile: delta (buy − sell)" : "Volume profile (buy | sell)"}</span>
    </div>
  );
}
