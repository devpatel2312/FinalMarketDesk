import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { APPS } from "../components/Shell";
import { StateChip } from "../components/sr/LevelCard";
import { Dot, Segmented, Sparkline } from "../components/ui";
import { api, useConfig, useMarket, useStatus } from "../lib/api";
import { duration, indian, pct } from "../lib/format";
import type { Quote } from "../lib/types";

function useSpark(id: string | null) {
  return useQuery({
    queryKey: ["spark", id], enabled: !!id, refetchInterval: 60_000, staleTime: 30_000,
    queryFn: async () => {
      const to = Date.now();
      const j = await api(`/api/compare/candles?instrument=${encodeURIComponent(id!)}&tf=5m&from=${to - 3 * 86_400_000}&to=${to}`);
      return (j.c as number[]).slice(-80);
    },
  });
}

function QuoteCard({ q, i }: { q: Quote; i: number }) {
  const spark = useSpark(q.id);
  const up = (q.chg ?? 0) >= 0;
  const fmt = (v: number | null) => (v === null ? "—" : indian(v, 2));
  return (
    <Link to={`/chain?s=${encodeURIComponent(q.name.toUpperCase())}`}
      className="panel rise flex items-center justify-between gap-3 p-4 hover:border-accent" style={{ animationDelay: `${120 + i * 40}ms` }}>
      <div className="min-w-0">
        <div className="text-[13px] font-semibold text-muted">{q.name}</div>
        <div className="num mt-0.5 text-[20px] font-semibold">{fmt(q.ltp)}</div>
        <div className={`num text-[13px] font-semibold ${up ? "text-up" : "text-down"}`}>{pct(q.chg_pct)}</div>
      </div>
      <Sparkline values={spark.data ?? []} up={up} />
    </Link>
  );
}

interface OverviewRow {
  symbol: string; segment: "INDEX" | "STOCK" | "MCX"; loaded: boolean; in_group: boolean; id: string | null; ltp: number | null; chg_pct: number | null;
  expiry: string | null; resistance: { strike: number; state: string } | null; support: { strike: number; state: string } | null;
}

type Group = "NSE" | "MCX" | "NIFTY50" | "BANKNIFTY" | "ALL";
const GROUPS: { value: Group; label: string }[] = [{ value: "NSE", label: "NSE Index" }, { value: "MCX", label: "MCX" },
  { value: "NIFTY50", label: "NIFTY 50 stocks" }, { value: "BANKNIFTY", label: "BANKNIFTY stocks" }, { value: "ALL", label: "All" }];

/** Live support / resistance of the loaded group. The group follows the clock (Settings > Session load schedule);
 *  picking another one makes the server load those instruments, also for the order-flow page. */
function LiveDetection() {
  const nav = useNavigate();
  const qc = useQueryClient();
  const [pending, setPending] = useState<Group | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const data = useQuery({ queryKey: ["overview"], queryFn: () => api<{ rows: OverviewRow[]; group: Group | "OFF" }>("/api/overview"), refetchInterval: pending ? 1_000 : 5_000 });
  const group = data.data?.group;
  const all = data.data?.rows ?? [];
  const find = q.trim().toUpperCase();
  const members = all.filter((r) => r.in_group);
  const rows = find ? all.filter((r) => r.symbol.includes(find)) : members;      // search looks at every instrument
  const arrived = pending !== null && group === pending && members.length > 0 && members.every((r) => r.loaded);
  useEffect(() => {
    if (!arrived) return;
    setPending(null);
    void qc.invalidateQueries({ queryKey: ["startup-symbols"] });
  }, [arrived, qc]);
  const pick = async (g: Group) => {
    if (g === (pending ?? group)) return;
    setPending(g); setErr(null); setQ("");
    try {
      await api("/api/session-group", { method: "PUT", body: JSON.stringify({ group: g }) });
      await qc.invalidateQueries({ queryKey: ["overview"] });
    } catch (e) {
      setPending(null);
      setErr(e instanceof Error ? e.message : "Could not load this group.");
    }
  };
  const ready = members.filter((r) => r.resistance || r.support).length;
  const level = (l: OverviewRow["support"]) => l?.strike != null
    ? <span className="inline-flex items-center gap-2"><b className="num">{indian(l.strike, 0)}</b>{l.state && <StateChip code={l.state} />}</span>
    : <span className="text-muted">—</span>;
  return (
    <section aria-label="Live support and resistance" className="panel rise mb-8 p-4" style={{ animationDelay: "160ms" }}>
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <h2 className="mr-auto text-[16px] font-semibold">Live support / resistance <span className="text-[13px] font-normal text-muted" role="status">· {pending ? `loading ${GROUPS.find((g) => g.value === pending)!.label}…`
          : `${members.length} instruments${members.length && ready < members.length ? `, ${ready} with levels so far` : ""}, nearest expiry`}</span></h2>
        <input className="field h-[34px] w-[160px] uppercase" placeholder="Search" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search symbol" />
        <div className="max-w-full overflow-x-auto whitespace-nowrap">
          <Segmented<Group | "OFF"> label="Instrument group" value={pending ?? group ?? "OFF"} onChange={(g) => void pick(g as Group)} options={GROUPS} />
        </div>
      </div>
      {err && <p role="alert" className="mb-2 text-[13px] text-down">{err}</p>}
      <div className="max-h-[560px] overflow-auto">
        <table className="w-full text-[14px]">
          <thead className="sticky top-0 bg-surface text-left text-[12.5px] text-muted">
            <tr><th className="py-2 pr-3">Symbol</th><th className="pr-3 text-right">LTP</th><th className="pr-3 text-right">Chg %</th>
              <th className="pr-3">Resistance</th><th className="pr-3">Support</th><th className="pr-3">Expiry</th></tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.symbol} className="cursor-pointer border-t border-line hover:bg-raised" onClick={() => nav(`/chain?s=${encodeURIComponent(r.symbol)}`)}>
                <td className="py-2 pr-3 font-semibold">{r.symbol} <span className="ml-1 text-[11px] font-normal text-muted">{r.loaded ? r.segment : `Click to load · ${r.segment}`}</span></td>
                <td className="num pr-3 text-right">{r.ltp == null ? "—" : indian(r.ltp, 2)}</td>
                <td className={`num pr-3 text-right ${(r.chg_pct ?? 0) >= 0 ? "text-up" : "text-down"}`}>{pct(r.chg_pct)}</td>
                <td className="pr-3">{level(r.resistance)}</td>
                <td className="pr-3">{level(r.support)}</td>
                <td className="num pr-3 text-muted">{r.expiry ?? "—"}</td>
              </tr>
            ))}
            {!rows.length && <tr><td colSpan={6} className="py-6 text-center text-muted">{find ? `No instrument matches “${q}”.` : data.isLoading || pending ? "Loading…" : "No instruments yet (waiting for the Nubra login)."}</td></tr>}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export default function DesktopPage() {
  const market = useMarket();
  const status = useStatus(10_000);
  const cfg = useConfig();
  const st = status.data;
  const m = market.data;
  const lines = useMemo<Record<string, string>>(() => {
    if (!st) return {} as Record<string, string>;
    const nifty = m?.indices?.[0];
    return {
      "/chain": nifty?.ltp ? `${nifty.name} ${indian(nifty.ltp, 2)} · ${pct(nifty.chg_pct)}` : "Live chain",
      "/settings": "Theme, highlights, columns",
    };
  }, [st, m]);
  const ms = m?.status;
  const feedsOk = st ? Object.values(st.feeds ?? {}).every((f: any) => f.state === "streaming" || String(f.state).startsWith("idle")) : null;

  return (
    <div className="home-glow min-h-full px-4 pb-28 pt-6 md:px-10 md:pt-10">
      <header className="rise mb-8 flex flex-wrap items-center gap-4">
        <img src="/icon.svg" alt="" className="h-11 w-11" />
        <div className="mr-auto">
          <h1 className="text-[26px] font-semibold tracking-tight">Market Terminal</h1>
          <div className="text-[14px] text-muted">
            Nubra {cfg.data?.env ?? ""} · NSE · BSE · MCX
          </div>
        </div>
        <button className="raised flex items-center gap-2 px-4 py-2 text-[14px] text-muted"
          onClick={() => window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true }))}>
          <Search className="h-4 w-4" /> Search <kbd className="rounded border border-line px-1.5 text-[11px]">Ctrl K</kbd>
        </button>
      </header>

      <nav aria-label="Apps" className="mb-8 grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-5">
        {APPS.map((a, i) => (
          <Link key={a.to} to={a.to} className="panel rise group flex flex-col gap-3 p-5 transition-colors hover:border-accent"
            style={{ animationDelay: `${200 + i * 35}ms` }}>
            <span className="grid h-12 w-12 place-items-center rounded-2xl bg-accent/15 text-accent transition-transform group-hover:scale-105">
              <a.icon className="h-6 w-6" aria-hidden />
            </span>
            <span className="text-[16px] font-semibold">{a.name}</span>
            <span className="num truncate text-[12.5px] text-muted">{lines[a.to] ?? " "}</span>
          </Link>
        ))}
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
            <div className="truncate text-[16px] font-semibold">
              {st ? `${Object.entries(st.feeds ?? {}).map(([k, f]: any) => `${k}: ${f.state}`).join(" · ") || "starting"}` : "—"}
            </div>
          </div>
        </div>
        <div className="panel rise flex items-center gap-3 p-4" style={{ animationDelay: "80ms" }}>
          <Dot ok={st ? !!st.login?.logged_in : null} />
          <div>
            <div className="text-[13px] font-semibold text-muted">Nubra login</div>
            <div className="text-[16px] font-semibold">{st ? (st.login?.logged_in ? "Logged in" : "Not logged in") : "—"}</div>
          </div>
        </div>
      </section>

      <section aria-label="Indices" className="mb-8 grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {(m?.indices ?? []).map((q: Quote, i: number) => <QuoteCard key={q.name} q={q} i={i} />)}
      </section>

      <LiveDetection />

    </div>
  );
}
