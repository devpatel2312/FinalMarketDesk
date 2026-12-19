/** Home: app tabs and a price list. Only last price and day change are loaded here, and only while this page is open;
 *  an option chain or order-flow chart starts loading when its instrument is opened. */
import { useQuery } from "@tanstack/react-query";
import { History, RotateCw, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { APPS } from "../components/Shell";
import { Dot, Segmented } from "../components/ui";
import { api, qs, useConfig, useMarket, useStatus } from "../lib/api";
import { duration, indian } from "../lib/format";
import { HistoryPicker } from "../replay/HistoryPicker";

type Group = "NSE" | "MCX" | "NIFTY50" | "BANKNIFTY" | "ALL";
const GROUPS: { value: Group; label: string }[] = [{ value: "NSE", label: "NSE Index" }, { value: "MCX", label: "MCX" },
  { value: "NIFTY50", label: "NIFTY 50 stocks" }, { value: "BANKNIFTY", label: "BANKNIFTY stocks" }, { value: "ALL", label: "All" }];
interface QuoteRow { symbol: string; segment: "INDEX" | "STOCK" | "MCX"; ltp: number | null; chg: number | null; chg_pct: number | null }

function Prices() {
  const nav = useNavigate();
  const [group, setGroup] = useState<Group>("NSE");
  const [find, setFind] = useState("");
  const q = useQuery({ queryKey: ["quotes", group], refetchInterval: 2_000,
    queryFn: () => api<{ rows: QuoteRow[]; ready: boolean }>(`/api/quotes?${qs({ group })}`) });
  const rows = (q.data?.rows ?? []).filter((r) => r.symbol.includes(find.trim().toUpperCase()));
  const tone = (v: number | null) => (v === null ? "text-muted" : v >= 0 ? "text-up" : "text-down");
  const signed = (v: number | null, suffix = "") => (v === null ? "—" : `${v >= 0 ? "+" : "−"}${indian(Math.abs(v), 2)}${suffix}`);
  const flow = (s: string) => `/orderflow?${qs({ s })}`;
  return (
    <section aria-label="Instruments" className="panel rise p-4" style={{ animationDelay: "160ms" }}>
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <h2 className="mr-auto text-[16px] font-semibold">Instruments
          {q.data && !q.data.ready && <span role="status" className="ml-2 text-[13px] font-normal text-muted">waiting for the Nubra login…</span>}</h2>
        <input className="field h-[34px] w-[140px] uppercase" placeholder="Search" value={find} aria-label="Search symbol" onChange={(e) => setFind(e.target.value)} />
        <div className="max-w-full overflow-x-auto whitespace-nowrap">
          <Segmented label="Instrument group" value={group} onChange={(g) => { setGroup(g); setFind(""); }} options={GROUPS} />
        </div>
      </div>
      <table className="w-full text-[14px]">
        <thead className="text-left text-[12.5px] text-muted">
          <tr><th className="py-2 pr-3">Instrument</th><th className="pr-3 text-right">Price</th><th className="hidden pr-3 text-right md:table-cell">Change</th>
            <th className="pr-2 text-right md:pr-3">Change<span className="hidden md:inline"> %</span></th><th><span className="sr-only">Open</span></th></tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.symbol} className="cursor-pointer border-t border-line hover:bg-raised" onClick={() => nav(`/chain?${qs({ s: r.symbol })}`)}>
              <td className="py-2 pr-3 font-semibold">
                <Link className="hover:text-accent" to={`/chain?${qs({ s: r.symbol })}`} onClick={(e) => e.stopPropagation()} title={`${r.symbol} option chain`}>{r.symbol}</Link></td>
              <td className="num pr-3 text-right font-semibold">{r.ltp === null ? "—" : indian(r.ltp, 2)}</td>
              <td className={`num hidden pr-3 text-right md:table-cell ${tone(r.chg)}`}>{signed(r.chg)}</td>
              <td className={`num pr-2 text-right leading-tight md:pr-3 ${tone(r.chg_pct)}`}>
                <span className="block text-[12.5px] md:hidden">{signed(r.chg)}</span>{signed(r.chg_pct, "%")}</td>
              <td className="w-px py-1.5 text-right">
                <Link to={flow(r.symbol)} onClick={(e) => e.stopPropagation()} aria-label={`${r.symbol} order flow`}
                  className="raised inline-flex h-[32px] items-center whitespace-nowrap px-2.5 text-[12.5px] font-semibold text-muted hover:text-ink">
                  <span className="md:hidden">Flow</span><span className="hidden md:inline">Order Flow</span></Link>
              </td>
            </tr>
          ))}
          {!rows.length && <tr><td colSpan={5} className="py-6 text-center text-muted">
            {q.isError ? "Prices are not available right now. Trying again…" : q.isLoading ? "Loading…" : find ? `No instrument matches “${find}” in this list.` : "No instruments."}</td></tr>}
        </tbody>
      </table>
    </section>
  );
}

/** Nubra login: the app logs in by itself when it starts, and again 1 to 10 minutes after a failed try; the button does it now. */
function LoginCard({ st, refresh }: { st: any; refresh: () => Promise<unknown> }) {
  const [asking, setAsking] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const failed = st?.boot?.state === "waiting", busy = asking || st?.boot?.state === "running";
  const left = st?.boot?.retry_at ? Math.max(0, Math.ceil((st.boot.retry_at - Date.now()) / 1000)) : null;
  const again = async () => {
    setAsking(true); setErr(null);
    try { await api("/api/nubra/relogin", { method: "POST" }); await refresh(); }
    catch (e) { setErr(e instanceof Error ? e.message : "Could not start the login."); } finally { setAsking(false); }
  };
  const text = !st ? "\u2014" : busy ? (st.login?.logged_in && !st.ready && !asking ? "Loading contracts\u2026" : "Logging in\u2026") : failed ? (st.login?.logged_in && !st.ready ? "Contracts not loaded" : "Login failed") : st.login?.logged_in ? "Logged in" : "Not logged in";
  return (
    <div className="panel rise flex items-center gap-3 p-4" style={{ animationDelay: "80ms" }} data-testid="login-card">
      <Dot ok={!st || busy ? null : !failed && !!st.login?.logged_in} />
      <div className="min-w-0 flex-1">
        <div className="text-[13px] font-semibold text-muted">Nubra login</div>
        <div className="text-[16px] font-semibold" role="status">{text}</div>
        {failed && !busy && <div className="line-clamp-2 break-words text-[12px] text-muted" title={st.login?.last_error ?? ""}>{st.login?.last_error ? `${st.login.last_error}. ` : ""}{left !== null && `Trying again in ${left < 60 ? `${left} s` : duration(left)}.`}</div>}
        {err && <div role="alert" className="text-[12px] text-down">{err}</div>}
      </div>
      {st && <button type="button" className={`${failed ? "btn" : "btn-ghost"} shrink-0`} disabled={busy} title="Log in to Nubra now" onClick={() => void again()}><RotateCw className={`h-4 w-4 ${busy ? "animate-spin" : ""}`} aria-hidden /> {st.login?.logged_in || failed ? "Re-login" : "Log in"}</button>}
    </div>
  );
}

const NOTE: Record<string, string> = { "/chain": "Opens with NIFTY", "/orderflow": "Opens with NIFTY", "/algo": "Test ideas on past days", "/settings": "Theme, highlights, columns" };

export default function DesktopPage() {
  const market = useMarket();
  const [ready, setReady] = useState(true);
  const status = useStatus(ready ? 10_000 : 1_000);                      // follow a login closely
  const settled = status.data ? status.data.ready && status.data.boot?.state !== "running" : true;
  useEffect(() => setReady(settled), [settled]);
  const cfg = useConfig();
  const [picking, setPicking] = useState(false);
  const st = status.data;
  const ms = market.data?.status;
  const feeds = Object.entries(st?.feeds ?? {}) as [string, any][];
  const feedsOk = !st ? null : feeds.every(([, f]) => f.state === "streaming" || String(f.state).startsWith("idle"));
  const card = "panel rise group flex flex-col gap-3 p-5 text-left transition-colors hover:border-accent";
  const face = (Icon: any, name: string, note?: string) => <>
    <span className="grid h-12 w-12 place-items-center rounded-2xl bg-accent/15 text-accent transition-transform group-hover:scale-105"><Icon className="h-6 w-6" aria-hidden /></span>
    <span className="text-[16px] font-semibold">{name}</span>
    <span className="truncate text-[12.5px] text-muted">{note ?? " "}</span>
  </>;

  return (
    <div className="home-glow min-h-full px-4 pb-28 pt-6 md:px-10 md:pt-10">
      <header className="rise mb-8 flex flex-wrap items-center gap-4">
        <img src="/icon.svg" alt="" className="h-11 w-11" />
        <div className="mr-auto">
          <h1 className="text-[26px] font-semibold tracking-tight">Market Terminal</h1>
          <div className="text-[14px] text-muted">Nubra {cfg.data?.env ?? ""} · NSE · BSE · MCX</div>
        </div>
        <button className="raised flex items-center gap-2 px-4 py-2 text-[14px] text-muted"
          onClick={() => window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true }))}>
          <Search className="h-4 w-4" /> Search <kbd className="rounded border border-line px-1.5 text-[11px]">Ctrl K</kbd>
        </button>
      </header>

      <nav aria-label="Apps" className="mb-8 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-7">
        {APPS.slice(0, 2).map((a) => <Link key={a.to} to={a.to} className={card}>{face(a.icon, a.name, NOTE[a.to])}</Link>)}
        <button type="button" className={card} aria-haspopup="dialog" onClick={() => setPicking(true)}>{face(History, "Historical", "Replay a past day")}</button>
        {APPS.slice(2).map((a) => <Link key={a.to} to={a.to} className={card}>{face(a.icon, a.name, NOTE[a.to])}</Link>)}
      </nav>

      <section aria-label="Status" className="mb-6 grid gap-3 md:grid-cols-3">
        <div className="panel rise flex items-center gap-3 p-4">
          <Dot ok={ms ? ms.open : null} />
          <div>
            <div className="text-[13px] font-semibold text-muted">Indian market</div>
            <div className="text-[16px] font-semibold">{ms ? (ms.open ? "Open" : `Closed · opens in ${duration(ms.seconds_to_open)}`) : "—"}</div>
          </div>
        </div>
        <div className="panel rise flex items-center gap-3 p-4" style={{ animationDelay: "40ms" }}>
          <Dot ok={feedsOk} />
          <div className="min-w-0">
            <div className="text-[13px] font-semibold text-muted">Nubra feed</div>
            <div className="truncate text-[16px] font-semibold">{st ? feeds.map(([k, f]) => `${k}: ${f.state}`).join(" · ") || (st.ready ? "ready" : "starting") : "—"}</div>
          </div>
        </div>
        <LoginCard st={st} refresh={() => status.refetch()} />
      </section>

      <Prices />
      {picking && <HistoryPicker onClose={() => setPicking(false)} />}
    </div>
  );
}
