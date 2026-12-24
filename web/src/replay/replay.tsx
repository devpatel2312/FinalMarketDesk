// Historical view: one past session replayed on the normal Option Chain / Order Flow pages. The pages ask useReplay();
// when it is set they read /api/replay at the chosen second instead of the live feeds.
import { useQuery } from "@tanstack/react-query";
import { CalendarDays, ChevronLeft, ChevronRight, Pause, Play, Radio, RotateCw } from "lucide-react";
import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, qs } from "../lib/api";
import { HistoryPicker } from "./HistoryPicker";

export interface ReplayInfo {
  symbol: string; date: string; start: number; end: number; complete: boolean; expiry: string; choice: string; strikes: string;
  expiries: string[]; options: number;
}
interface LoadState extends Partial<ReplayInfo> { state: "running" | "done" | "error"; date: string; done?: number; total?: number; error?: string | null;
  /** TrueData: today goes on from the live feed */
  live?: boolean; feed_error?: string | null;
  /** TrueData today: shown from the live feed's snapshot while the session's history still loads */
  history?: { done?: number; total?: number; error?: string } }
export interface Clock { t: number; next_tick: number | null; prev_tick: number | null }

export type Source = "nubra" | "truedata";
/** where a source's historical view is served and shown */
export const SOURCES: Record<Source, { api: string; page: string }> = { nubra: { api: "/api/replay", page: "/history" }, truedata: { api: "/api/tdreplay", page: "/truedata" } };

export interface Replay {
  info: ReplayInfo; key: string; t: number;
  /** where the data comes from: its API ("/api/replay" or "/api/tdreplay") */
  source: Source; api: string;
  /** query string of the loaded session and moment, plus extras */
  q: (extra?: Record<string, unknown>) => string;
  setClock: (c: Clock | undefined) => void;
  /** change symbol (s), date (d), expiry (e) or strikes (n) */
  set: (c: Record<string, string>) => void;
  /** address of a historical page at the same moment */
  to: (page: "chain" | "orderflow", extra?: Record<string, unknown>) => string;
  bar: ReactNode;
}

const Ctx = createContext<Replay | null>(null);
export const useReplay = () => useContext(Ctx);

export const STEPS = [{ value: 0, label: "Next tick" }, ...[1, 3, 5, 6, 9].map((n) => ({ value: n, label: `${n} min` }))];
const HMS = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
export const hms = (t: number) => HMS.format(new Date(t));

/** Where a skip lands: a number of minutes, or (0) the next / previous second in which something traded or moved. */
export function skipTo(t: number, minutes: number, dir: 1 | -1, clock: Clock | null, start: number, end: number): number {
  const tick = dir > 0 ? clock?.next_tick : clock?.prev_tick;
  const to = minutes ? t + dir * minutes * 60_000 : clock?.t === t ? tick ?? t : t;
  return Math.min(end, Math.max(start, to));
}

const btn = "raised grid h-[34px] place-items-center px-2.5 text-muted hover:text-ink disabled:opacity-40";

/** Indian market hours on a weekday (holidays are not known here: the server says whether today has a session). */
export function marketOpen(now = new Date()): boolean {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
    .formatToParts(now).map((x) => [x.type, x.value]));
  const m = Number(p.hour) * 60 + Number(p.minute);
  return !["Sat", "Sun"].includes(p.weekday) && m >= 9 * 60 + 15 && m < 15 * 60 + 30;
}

export function ReplayProvider({ kind, children, source = "nubra" }: { kind: "chain" | "orderflow"; children: ReactNode; source?: Source }) {
  const { api: root, page } = SOURCES[source];
  const [params, setParams] = useSearchParams();
  const s = (params.get("s") ?? "NIFTY").toUpperCase(), d = params.get("d") ?? undefined;
  const e = params.get("e") ?? "current", n = params.get("n") ?? "10";
  const base = useMemo(() => ({ symbol: s, date: d, expiry: e, strikes: n }), [s, d, e, n]);
  const key = `${source}|${s}|${d ?? ""}|${e}|${n}`;
  const load = useQuery({ queryKey: ["replay-load", key], queryFn: () => api<LoadState>(`${root}/load?${qs(base)}`), retry: false,
    staleTime: 0, gcTime: 0, refetchInterval: (q) => (q.state.data?.state === "running" ? 800 : q.state.data?.live ? 1000 : false) });
  const live = !!load.data?.live;
  const [follow, setFollow] = useState(true);              // live: the page stays at the newest second
  const info = load.data?.state === "done" ? (load.data as ReplayInfo) : null;

  // the time of day is kept when the date, symbol or expiry changes
  const [sod, setSod] = useState<number | null>(null);            // ms since the session start
  const wanted = useRef(Number(params.get("t")) || 0);
  const tParam = params.get("t");
  useEffect(() => {                                             // a time chosen in the picker while the page is open
    const x = Number(tParam);
    if (x) { wanted.current = x; setSod(null); setFollow(false); }
  }, [tParam]);
  // the TrueData pages without a chosen day open at the newest moment (live, or the last tick of the last session)
  const latest = source === "truedata" && !d && !params.get("t");
  const first = info && wanted.current >= info.start && wanted.current <= info.end ? wanted.current - info.start : latest && info ? info.end - info.start : 60_000;
  const t = info ? (live && follow ? info.end : Math.min(info.end, info.start + (sod ?? first))) : 0;
  const setT = useCallback((x: number) => { if (info) { setFollow(false); setSod(Math.min(info.end, Math.max(info.start, x)) - info.start); } }, [info]);
  useEffect(() => {                                                // a reload or a copied address opens the same moment
    if (!info) return;
    const u = new URL(window.location.href);
    u.searchParams.set("t", String(t)); u.searchParams.set("d", info.date);
    window.history.replaceState(window.history.state, "", u);
  }, [info, t]);

  const [clock, setClockState] = useState<Clock | null>(null);
  const setClock = useCallback((c: Clock | undefined) => { if (c) setClockState({ t: c.t, next_tick: c.next_tick, prev_tick: c.prev_tick }); }, []);
  const [step, setStep] = useState(1);
  const [playing, setPlaying] = useState(false);
  const skip = (dir: 1 | -1) => { if (info) setT(skipTo(t, step, dir, clock, info.start, info.end)); };
  const skipRef = useRef(skip);
  skipRef.current = skip;
  useEffect(() => {
    if (!playing) return;
    const id = setInterval(() => skipRef.current(1), 1000);
    return () => clearInterval(id);
  }, [playing]);
  useEffect(() => { if (info && t >= info.end && !live) setPlaying(false); }, [info, t, live]);
  useEffect(() => {
    const on = (ev: KeyboardEvent) => {
      const el = ev.target as HTMLElement;
      if (/^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (ev.key === "ArrowRight") { ev.preventDefault(); skipRef.current(1); }
      if (ev.key === "ArrowLeft") { ev.preventDefault(); skipRef.current(-1); }
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, []);

  const set = useCallback((c: Record<string, string>) => {
    setPlaying(false); setClockState(null);
    if (info) setSod(t - info.start);
    const p = new URLSearchParams(window.location.search);
    p.delete("t"); p.delete("k");
    if (c.s || c.d) p.delete("e");                                 // another day or symbol has its own expiries
    for (const [k, v] of Object.entries(c)) p.set(k, v);
    setParams(p);
  }, [setParams, info, t]);

  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  const open = marketOpen();
  const [picking, setPicking] = useState(false);
  const err = load.error?.message ?? (load.data?.state === "error" ? load.data.error : null);
  const by = step ? `${step} min` : "one tick";
  const bar = (
    <section aria-label="Historical playback" className="panel mb-2 flex flex-wrap items-center gap-2 px-3 py-2" style={{ borderColor: "#f59e0b" }}>
      {live ? <span className="rounded-full bg-up/20 px-2.5 py-1 text-[12px] font-bold text-up">TrueData · Live</span>
        : <span className="rounded-full bg-[#f59e0b]/20 px-2.5 py-1 text-[12px] font-bold text-[#b45309] dark:text-[#fbbf24]">{source === "truedata" ? "TrueData · Historical" : "Historical"}</span>}
      <input type="date" className="field h-[34px] !py-0" aria-label="Date" max={today} value={info?.date ?? load.data?.date ?? d ?? ""}
        onChange={(ev) => { if (ev.target.value) set({ d: ev.target.value }); }} />
      {info && <>
        <button type="button" className={btn} aria-label={`Back ${by}`} title={`Back ${by} (←)`} disabled={t <= info.start} onClick={() => skip(-1)}><ChevronLeft className="h-4 w-4" /></button>
        <button type="button" className={btn} aria-label={playing ? "Pause" : "Play"} disabled={t >= info.end} onClick={() => setPlaying(!playing)}>
          {playing ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}</button>
        <button type="button" className={`${btn} !flex items-center gap-1 text-[13px] font-semibold`} title={`Skip ${by} (→)`} disabled={t >= info.end} onClick={() => skip(1)}>
          Skip <ChevronRight className="h-4 w-4" aria-hidden /></button>
        <select className="field h-[34px] !py-0 font-semibold" aria-label="Skip by" value={step} onChange={(ev) => setStep(Number(ev.target.value))}>
          {STEPS.map((x) => <option key={x.value} value={x.value}>{x.label}</option>)}
        </select>
        <b className="num w-[82px] text-center text-[17px]">{hms(t)}</b>
        <input type="range" className="min-w-[140px] flex-1" aria-label="Time of day" aria-valuetext={hms(t)} min={info.start} max={info.end} step={1000} value={t}
          onChange={(ev) => { setPlaying(false); setT(Number(ev.target.value)); }} />
        {live && <button type="button" className={`${btn} !flex items-center gap-1.5 text-[12.5px] font-bold ${follow ? "!text-up" : ""}`} aria-pressed={follow}
          title={follow ? "Showing the newest second of the live feed" : "Go to the newest second and follow it"} onClick={() => setFollow(true)}>
          <Radio className="h-3.5 w-3.5" aria-hidden /> {follow ? "Live" : "Go live"}</button>}
        {live && load.data?.feed_error && <span role="alert" className="text-[12.5px] text-down">{load.data.feed_error}</span>}
        {load.data?.history && (load.data.history.error
          ? <span role="alert" className="text-[12.5px] text-down" title={load.data.history.error}>Live from the feed only: today&rsquo;s history could not be loaded</span>
          : <span role="status" className="text-[12.5px] text-muted">Live now · loading today&rsquo;s history{load.data.history.total ? <> <b className="num text-ink">{load.data.history.done}/{load.data.history.total}</b></> : "\u2026"}</span>)}
        {!info.complete && !live && source === "nubra" && (
          <button type="button" className={`${btn} !flex items-center gap-1.5 text-[12.5px]`} title="This session is still running"
            onClick={() => { void api(`${root}/load?${qs({ ...base, refresh: true })}`).then(() => load.refetch()); }}>
            <RotateCw className="h-3.5 w-3.5" aria-hidden /> Newer data</button>)}
      </>}
      {!info && !err && <span role="status" className="text-[13px] text-muted">
        {load.data?.total ? <>Loading the session <b className="num text-ink">{load.data.done}/{load.data.total}</b> options…</> : "Loading the session…"}</span>}
      {source === "nubra" && <Link to={`/${kind}?s=${encodeURIComponent(s)}`} className={`${btn} ml-auto !flex items-center gap-1.5 text-[12.5px] font-semibold`}>
        <Radio className="h-3.5 w-3.5" aria-hidden /> Live</Link>}
      {source === "truedata" && !live && (open
        ? (info?.date ?? d) !== today && <button type="button" className={`${btn} !flex items-center gap-1.5 text-[12.5px] font-bold !text-up`} onClick={() => { setFollow(true); set({ d: today }); }}>
            <Radio className="h-3.5 w-3.5" aria-hidden /> Go to today (live)</button>
        : <span className="text-[12.5px] text-muted" title="TrueData live feed">Live from 09:15 to 15:30 on trading days: open today&rsquo;s date then.</span>)}
      {source === "truedata" && <button type="button" className={`${btn} !flex items-center gap-1.5 text-[12.5px] font-semibold`} onClick={() => setPicking(true)}>
        <CalendarDays className="h-3.5 w-3.5" aria-hidden /> Historic</button>}
      {picking && <HistoryPicker source="truedata" page={kind} start={s} onClose={() => setPicking(false)} />}
      {source === "truedata" && <Link to={`${page}/${kind === "chain" ? "orderflow" : "chain"}?${qs({ s, d: info?.date ?? d, n, t })}`} className={`${btn} ml-auto !flex items-center gap-1.5 text-[12.5px] font-semibold`}>
        {kind === "chain" ? "Order flow" : "Option chain"} at this time</Link>}
    </section>
  );
  if (!info) return (
    <div className="pt-3">{bar}
      {err && <div role="alert" className="panel p-6 text-center text-[14px]">
        <p className="text-down">{err}</p>
        <button type="button" className="btn-ghost mt-3" onClick={() => load.refetch()}>Try again</button>
      </div>}
    </div>
  );
  const value: Replay = {
    info, key: `${key}|${info.date}|${info.end}`, t, setClock, set, bar, source, api: root,
    q: (extra = {}) => qs({ ...base, date: info.date, t, ...extra }),
    to: (to, extra = {}) => `${page}/${to}?${qs({ s, d: info.date, e, n, t, ...extra })}`,
  };
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/** Price move since the previous close, e.g. "▼ −233.90 (−0.90%)" in red. */
export function PriceChange({ chg, pct }: { chg: number | null | undefined; pct: number | null | undefined }) {
  if (chg == null || pct == null) return null;
  const up = chg >= 0;
  return (
    <span className={`num ml-1.5 whitespace-nowrap font-semibold ${up ? "text-up" : "text-down"}`} title="Change since the previous close">
      {up ? " ▲ +" : " ▼ −"}{Math.abs(chg).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ({up ? "+" : "−"}{Math.abs(pct).toFixed(2)}%)
    </span>
  );
}
