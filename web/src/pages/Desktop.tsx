import { useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { APPS } from "../components/Shell";
import { Dot, Sparkline } from "../components/ui";
import { api, useConfig, useMarket, useStatus } from "../lib/api";
import { duration, indian, pct } from "../lib/format";
import type { Quote } from "../lib/types";

function useSpark(id: string | null, crypto: boolean) {
  return useQuery({
    queryKey: ["spark", id], enabled: !!id, refetchInterval: 60_000, staleTime: 30_000,
    queryFn: async () => {
      const to = Date.now();
      const j = await api(`/api/candles?instrument=${encodeURIComponent(id!)}&tf=5m&from=${to - (crypto ? 24 : 7) * 3600_000}&to=${to}`);
      return (j.c as number[]).slice(-80);
    },
  });
}

function QuoteCard({ q, crypto, i }: { q: Quote; crypto: boolean; i: number }) {
  const spark = useSpark(q.id, crypto);
  const up = (q.chg ?? 0) >= 0;
  const fmt = (v: number | null) => (v === null ? "—" : crypto ? v.toLocaleString("en-US", { maximumFractionDigits: 2 }) : indian(v, 2));
  return (
    <Link to={crypto ? `/crypto/charts?i=${encodeURIComponent(q.id ?? "")}` : `/charts?i=${encodeURIComponent(q.id ?? "")}`}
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

export default function DesktopPage() {
  const market = useMarket();
  const status = useStatus(10_000);
  const cfg = useConfig();
  const st = status.data;
  const m = market.data;
  const lines = useMemo<Record<string, string>>(() => {
    if (!st) return {} as Record<string, string>;
    const nifty = m?.indices?.[0];
    const btc = m?.crypto?.[0];
    const running = st.schedules?.filter((s: any) => s.running).length ?? 0;
    const p = st.pipeline;
    return {
      "/chain": nifty?.ltp ? `${nifty.name} ${indian(nifty.ltp, 2)} · ${pct(nifty.chg_pct)}` : "Live chain",
      "/crypto/chain": btc?.ltp ? `BTC ${btc.ltp.toLocaleString("en-US", { maximumFractionDigits: 0 })}` : "Binance options",
      "/charts": "Indices, stocks, futures, options",
      "/crypto/charts": "Spot and perpetual",
      "/depth": "20-level order book",
      "/crypto/depth": "Binance order book",
      "/history": "1-minute playback, per-second zoom",
      "/recorder": `${running} schedule${running === 1 ? "" : "s"} running · ${indian(p?.inserted ?? 0)} rows`,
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
            {cfg.data?.mock ? "Mock data (USE_MOCK=1)" : `Nubra ${cfg.data?.env ?? ""}`} · Indian markets &amp; crypto
          </div>
        </div>
        <button className="raised flex items-center gap-2 px-4 py-2 text-[14px] text-muted"
          onClick={() => window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true }))}>
          <Search className="h-4 w-4" /> Search <kbd className="rounded border border-line px-1.5 text-[11px]">Ctrl K</kbd>
        </button>
      </header>

      <section aria-label="Status" className="mb-6 grid gap-3 md:grid-cols-3">
        <div className="panel rise flex items-center gap-3 p-4">
          <Dot ok={ms ? ms.open : null} />
          <div>
            <div className="text-[13px] font-semibold text-muted">Indian market</div>
            <div className="text-[16px] font-semibold">{ms ? (ms.open ? (ms.mock ? "Open (mock)" : "Open") : `Closed · opens in ${duration(ms.seconds_to_open)}`) : "—"}</div>
          </div>
        </div>
        <Link to="/recorder" className="panel rise flex items-center gap-3 p-4 hover:border-accent" style={{ animationDelay: "40ms" }}>
          <Dot ok={feedsOk} />
          <div className="min-w-0">
            <div className="text-[13px] font-semibold text-muted">Recorder health</div>
            <div className="truncate text-[16px] font-semibold">
              {st ? `${Object.entries(st.feeds ?? {}).map(([k, f]: any) => `${k}: ${f.state}`).join(" · ")}` : "—"}
            </div>
          </div>
        </Link>
        <div className="panel rise flex items-center gap-3 p-4" style={{ animationDelay: "80ms" }}>
          <Dot ok={st ? st.pipeline.insert_errors === 0 : null} />
          <div>
            <div className="text-[13px] font-semibold text-muted">Storage</div>
            <div className="num text-[16px] font-semibold">{st ? `${indian(st.pipeline.inserted)} rows · WAL ${st.pipeline.wal_segments}` : "—"}</div>
          </div>
        </div>
      </section>

      <section aria-label="Indices" className="mb-3 grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {(m?.indices ?? []).map((q: Quote, i: number) => <QuoteCard key={q.name} q={q} crypto={false} i={i} />)}
      </section>
      <section aria-label="Crypto" className="mb-8 grid grid-cols-2 gap-3 xl:grid-cols-4">
        {(m?.crypto ?? []).map((q: Quote, i: number) => <QuoteCard key={q.name} q={q} crypto i={i + 4} />)}
      </section>

      <nav aria-label="Apps" className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-5">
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
    </div>
  );
}
