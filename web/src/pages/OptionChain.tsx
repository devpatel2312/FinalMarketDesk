import { useQuery } from "@tanstack/react-query";
import { Activity, Columns3, Maximize2, Minimize2 } from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ChainTable, fmtNum } from "../components/chain/ChainTable";
// the strike panel pulls in the chart + depth code (~180 KB) - load it only when a strike is tapped
const StrikePanel = lazy(() => import("../components/chain/Sheets").then((m) => ({ default: m.StrikePanel })));
import { ErrorState, Select, Skeleton } from "../components/ui";
import { api, qs, useConfig, useExpiries, usePollingInterval } from "../lib/api";
import { applyChainDiff } from "../lib/chainDiff";
import { useLive } from "../lib/live";
import { usePrefs, useView } from "../lib/store";
import { ColumnsPanel } from "../components/chain/ColumnsPanel";
import { FuturesRow } from "../components/FuturesRow";
import { LevelCard } from "../components/sr/LevelCard";
import { SRDrawer } from "../components/sr/SRDrawer";
import { restartSRScenario, useSR, useSRScenario } from "../lib/sr";
import { Play, RotateCcw, Square } from "lucide-react";
import type { Chain, Row } from "../lib/types";
import { WEAK_COLOR } from "../components/chain/ChainTable";

function usePullToRefresh(onRefresh: () => void) {
  const start = useRef<number | null>(null);
  return {
    onTouchStart: (e: React.TouchEvent) => { start.current = window.scrollY <= 0 ? e.touches[0].clientY : null; },
    onTouchEnd: (e: React.TouchEvent) => {
      if (start.current !== null && e.changedTouches[0].clientY - start.current > 90) onRefresh();
      start.current = null;
    },
  };
}

const PHONE_MQ = "(max-width: 767.98px)";
/** true below Tailwind's md breakpoint (768 px) - follows resizes / rotation */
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

function window_(all: Row[], atm: number | null, n: number): Row[] {
  // strikes listed in the instrument master but with no quote on either side are just noise
  const rows = all.filter((r) => r.ce?.ltp != null || r.pe?.ltp != null || r.ce?.oi || r.pe?.oi);
  if (!n || atm === null) return rows;
  const i = rows.findIndex((r) => r.strike === atm);
  if (i < 0) return rows;
  return rows.slice(Math.max(0, i - n), i + n + 1);
}

export default function OptionChainPage({ crypto = false }: { crypto?: boolean }) {
  const cfg = useConfig();
  const [params, setParams] = useSearchParams();
  const p = usePrefs();
  const symbols: string[] = crypto ? (cfg.data?.crypto_option_underlyings ?? ["BTC", "ETH"]) : (cfg.data?.indices ?? ["NIFTY", "SENSEX", "BANKNIFTY", "FINNIFTY"]);
  const symbol = params.get("s") ?? symbols[0] ?? (crypto ? "BTC" : "NIFTY");
  const exps = useExpiries(crypto ? "" : symbol);
  const [strike, setStrike] = useState<number | null>(null);
  const [colsOpen, setColsOpen] = useState(false);
  const basis = crypto ? "spot" : p.basis;

  const q = useQuery({
    queryKey: ["chain", crypto, symbol, params.get("e"), basis],
    queryFn: () => crypto
      ? api<Chain>(`/api/crypto/chain/live?${qs({ underlying: symbol, expiry: params.get("e") })}`)
      : api<Chain>(`/api/chain/live?${qs({ symbol, expiry: params.get("e") ?? exps.data?.[0], basis })}`),
    enabled: crypto || !!exps.data,
    refetchInterval: usePollingInterval(),
  });
  const expiry = params.get("e") ?? q.data?.expiry ?? exps.data?.[0] ?? "";
  const expiryList: string[] = crypto ? (q.data?.expiries ?? []) : (exps.data ?? []);

  const [chain, setChain] = useState<Chain | null>(null);
  const [flash, setFlash] = useState<{ m: Map<string, number>; seq: number }>({ m: new Map(), seq: 0 });
  useEffect(() => { if (q.data) setChain(q.data); }, [q.data]);
  const liveKey = expiry ? `${symbol}|${expiry}|${basis}` : null;
  useLive("chain", liveKey, useCallback((msg: any) => {
    if (msg.full) {
      // the live socket's first frame usually repeats what the initial request just loaded: skip that re-render
      setChain((c) => (c && c.symbol === msg.full.symbol && c.expiry === msg.full.expiry && c.data_ts === msg.full.data_ts ? c : msg.full));
      return;
    }
    setChain((c) => {
      if (!c) return c;
      const r = applyChainDiff(c, msg.diff);
      setFlash((f) => ({ m: r.changed, seq: f.seq + 1 }));
      return r.chain;
    });
  }, []));

  const rows = useMemo(() => (chain ? window_(chain.rows, chain.atm, p.strikesAround) : []), [chain, p.strikesAround]);
  const pull = usePullToRefresh(() => q.refetch());
  const grouping = crypto ? "intl" : "indian";
  const dataTs = chain?.data_ts ?? null;
  // support / resistance: one level, one metric (docs/SR_SPEC.md section 1) from the S/R engine
  const sr = useSR(symbol, expiry, basis, !!expiry);
  const fk = (n: number) => fmtNum(n, 0, grouping);
  const srStatus = sr.isLoading ? "loading…" : sr.error ? "not available yet" : undefined;
  // USE_MOCK: scenario player walks both sides through every state (SR_SPEC section 2)
  const [playing, setPlaying] = useState(false);
  const scen = useSRScenario(!!cfg.data?.mock && playing);
  const srShown = playing && scen.data ? scen.data : sr.data;
  // S/R history drawer (SR_SPEC section 3): opened from the cards or the S/R chips in the chain
  const [srSide, setSrSide] = useState<"S" | "R" | null>(null);

  // full option-chain view (hides app chrome; real browser fullscreen where allowed)
  const { full, setFull } = useView();
  const toggleFull = () => {
    const next = !full;
    setFull(next);
    try {
      // phones: no browser fullscreen - it locks the viewport to the device width, which blocks
      // the laptop-width layout and pinch zoom below
      const phone = Math.min(window.screen.width, window.screen.height) < 768;
      if (next && !phone && !document.fullscreenElement) document.documentElement.requestFullscreen?.().catch(() => {});
      if (!next && document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
    } catch { /* fullscreen not supported (e.g. iPhone Safari) - chrome is hidden anyway */ }
  };
  useEffect(() => {
    const onFs = () => { if (!document.fullscreenElement) setFull(false); };
    // only when full view is on: an unconditional state update here re-renders mid-keypress and can swallow other Escape handlers
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && useView.getState().full) setFull(false); };
    document.addEventListener("fullscreenchange", onFs);
    window.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("fullscreenchange", onFs); window.removeEventListener("keydown", onKey); setFull(false); };
  }, [setFull]);

  // Phones in full view: lay the page out at laptop width and let the browser scale it to the
  // screen. A page that already fits the screen can't be pinch-zoomed out, so this is what makes
  // the full chain visible at once (laptop layout) and pinch zoom in/out work natively.
  useEffect(() => {
    const meta = document.querySelector('meta[name="viewport"]');
    if (!meta) return;
    const phone = Math.min(window.screen.width, window.screen.height) < 768;
    if (!full || !phone) return;
    const original = meta.getAttribute("content") ?? "";
    const w = 1440;
    const fit = (window.screen.width / w).toFixed(3);
    meta.setAttribute("content", `width=${w}, initial-scale=${fit}, minimum-scale=${fit}, maximum-scale=5, user-scalable=yes`);
    return () => { meta.setAttribute("content", original); window.scrollTo({ left: 0 }); };
  }, [full]);

  // the top block (selectors, futures, levels, legend) sticks on desktop/tablet; on phones only the
  // futures row sticks (the whole block would cover the table). The column header sticks right under.
  const phone = usePhone();
  const topRef = useRef<HTMLDivElement>(null);
  const futRef = useRef<HTMLDivElement>(null);
  const [topH, setTopH] = useState(0);
  useLayoutEffect(() => {
    let raf = 0;
    const h = (el: HTMLElement | null) => (el && getComputedStyle(el).position === "sticky" ? el.offsetHeight : 0);
    const measure = () => setTopH(h(topRef.current) + h(futRef.current));
    const schedule = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; measure(); }); };
    measure();
    const ro = new ResizeObserver(schedule);
    for (const el of [topRef.current, futRef.current]) if (el) ro.observe(el);
    window.addEventListener("resize", schedule);
    return () => { ro.disconnect(); window.removeEventListener("resize", schedule); cancelAnimationFrame(raf); };
  }, [phone]);

  const setSymbol = (s: string) => setParams({ s });
  const setExpiry = (e: string) => setParams({ s: symbol, e });

  return (
    <div {...pull}>
      {/* phones: the futures row is pinned to the top of the screen, always visible */}
      {phone && (
        <div ref={futRef} className="sticky top-0 z-30 -mx-3 bg-bg px-3 pt-2" data-testid="futures-sticky">
          <FuturesRow symbol={symbol} crypto={crypto} grouping={grouping} />
        </div>
      )}
      {/* sticky top block: control bar + levels + legend (desktop/tablet; on phones it would cover the table) */}
      <div ref={topRef} className={`z-30 -mx-3 bg-bg px-3 pt-3 md:sticky md:top-0 ${full ? "md:-mx-3 md:px-3" : "md:-mx-6 md:px-6 md:pt-6"}`}>
      {/* a) control bar */}
      <div className="panel mb-3 flex flex-wrap items-center gap-2 p-2.5">
        <Select label="Symbol" value={symbol} onChange={setSymbol} options={symbols.map((s) => ({ value: s, label: s }))} />
        <Select label="Expiry" value={expiry} onChange={setExpiry} options={expiryList.map((e) => ({ value: e, label: e }))} />
        <button type="button" onClick={toggleFull} className="raised grid h-[38px] w-[38px] place-items-center text-muted hover:text-ink"
          aria-label={full ? "Close full option chain view" : "Full option chain view"} title={full ? "Close full view (Esc)" : "Full view"}>
          {full ? <Minimize2 className="h-4 w-4" aria-hidden /> : <Maximize2 className="h-4 w-4" aria-hidden />}
        </button>
        <button type="button" onClick={() => setColsOpen(true)} data-testid="columns-button"
          className="raised flex h-[38px] items-center gap-1.5 px-3 text-[14px] font-semibold text-muted hover:text-ink"
          aria-label={`Columns: ${p.columns.length} shown. Add or remove columns`} title="Add / remove columns">
          <Columns3 className="h-4 w-4" aria-hidden /> Columns <span className="num rounded bg-raised px-1.5 text-[12px]">{p.columns.length}</span>
        </button>
        <Link to={`${crypto ? "/crypto" : ""}/orderflow?${qs({ s: symbol, e: expiry })}`}
          className="btn h-[38px] gap-1.5" title="Open the options order-flow chart (liquidity ladder + footprint) for this symbol and expiry">
          <Activity className="h-4 w-4" aria-hidden /> Order-Flow Chart
        </Link>
        <div className="ml-auto flex items-center gap-2 text-[14px]" aria-live="polite">
          <span className="text-muted">Data as of</span>
          <span className="num font-semibold">{dataTs ? fmtDataTime(dataTs) : "—"}</span>
        </div>
      </div>

      {/* a2) futures: every active expiry with its difference vs the index (TASK 4) */}
      {!phone && <FuturesRow symbol={symbol} crypto={crypto} grouping={grouping} />}

      {/* b) summary strip */}
      {chain && (
        <div className="mb-3 grid gap-3 md:grid-cols-[1fr_auto_1fr]">
          <LevelCard title="Resistance" side={srShown?.resistance} fmt={fk} tone="up" status={srStatus} onOpen={() => setSrSide("R")} />
          <div className="panel flex flex-wrap items-center justify-center gap-x-5 gap-y-1 px-4 py-3 text-[14px]">
            <span>Spot <b className="num">{fmtNum(chain.spot, 2, grouping)}</b></span>
            <span>Lot <b className="num">{chain.lot_size}</b></span>
          </div>
          <LevelCard title="Support" side={srShown?.support} fmt={fk} tone="down" align="end" status={srStatus} onOpen={() => setSrSide("S")} />
          {cfg.data?.mock && (
            <div className="flex flex-wrap items-center gap-2 text-[13px] md:col-span-3" data-testid="sr-scenario">
              <button type="button" className="chip" aria-pressed={playing} onClick={() => setPlaying((x) => !x)}>
                {playing ? <Square className="h-3.5 w-3.5" aria-hidden /> : <Play className="h-3.5 w-3.5" aria-hidden />}
                {playing ? "Stop scenario player" : "Scenario player (mock)"}
              </button>
              {playing && scen.data && (
                <>
                  <span className="font-semibold" data-testid="sr-scenario-step">Step {scen.data.scenario.step}/{scen.data.scenario.steps}:</span>
                  <span>{scen.data.scenario.title}</span>
                  <span className="num text-muted">· next in {Math.ceil(scen.data.scenario.next_in)}s</span>
                  <button type="button" className="icon-btn" aria-label="Restart scenario" title="Restart from step 1"
                    onClick={() => restartSRScenario().then(() => scen.refetch())}><RotateCcw className="h-4 w-4" /></button>
                  <span className="text-muted">Scripted demo levels (strikes 24,000-26,000), not the chain below.</span>
                </>
              )}
            </div>
          )}
        </div>
      )}

      {/* legend */}
      {chain && (
        <div className="mb-2 flex flex-wrap items-center gap-3 text-[12.5px] text-muted">
          {p.highlightOn && p.maxOn && <span className="inline-flex items-center gap-1.5"><i className="h-3 w-3 rounded" style={{ background: p.colorMax }} /> Highest (100%)</span>}
          {p.highlightOn && p.nearOn && <span className="inline-flex items-center gap-1.5"><i className="h-3 w-3 rounded" style={{ background: WEAK_COLOR }} /> WTT / WTB (2nd highest ≥ {p.threshold}%)</span>}
          {p.highlightOn && p.nearOn && <span className="inline-flex items-center gap-1.5"><i className="h-3 w-3 rounded" style={{ background: p.colorNear }} /> ≥ {p.threshold}% of max</span>}
          <span>Greek change vs <b>{p.baseline === "open" ? "day open" : "previous close"}</b></span>
        </div>
      )}
      </div>

      {/* c) table */}
      {q.isLoading || (!chain && !q.error) ? <Skeleton rows={10} /> : q.error && !chain ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : chain && (
        <ChainTable chain={chain} rows={rows} columns={p.columns} flash={flash.m} flashSeq={flash.seq} onStrike={setStrike} grouping={grouping} stickyTop={topH} centerKey={full ? "full" : "normal"} onSR={setSrSide} />
      )}

      <ColumnsPanel open={colsOpen} onClose={() => setColsOpen(false)} rows={chain?.rows} />

      <SRDrawer open={srSide !== null} onClose={() => setSrSide(null)} side={srSide ?? "S"} onSide={setSrSide}
        symbol={symbol} expiry={expiry} scenario={playing && !!cfg.data?.mock} current={srShown} fmt={fk} />
      {chain && strike !== null && (
        <Suspense fallback={null}><StrikePanel chain={chain} strike={strike} onClose={() => setStrike(null)} crypto={crypto} /></Suspense>
      )}
    </div>
  );
}


/** "28-11-2026 15:31:34" in IST. Formatters are created once - building Intl formatters is slow. */
const DATE_FMT = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", day: "2-digit", month: "2-digit", year: "numeric" });
const TIME_FMT = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
function fmtDataTime(ms: number): string {
  const d = new Date(ms);
  return `${DATE_FMT.format(d).replace(/\//g, "-")} ${TIME_FMT.format(d)}`;
}
