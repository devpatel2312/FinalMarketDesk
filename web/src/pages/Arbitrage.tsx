import { useQuery } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, RefreshCw, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { indian } from "../lib/format";

type SpreadRow = {
  symbol: string; stock_price: number | null; stock_id: string | null; future_price: number | null; future_id: string | null;
  future_label: string | null; expiry: string | null; difference_points: number | null; difference_pct: number | null; missing: string | null;
};
type Result = { rows: SpreadRow[]; market_open: boolean; server_ts: number };
type SortKey = "difference_points" | "difference_pct";

export default function ArbitragePage() {
  const [sort, setSort] = useState<SortKey>("difference_points");
  const [ascending, setAscending] = useState(false);
  const [search, setSearch] = useState("");
  // This page may be opened while Nubra is still logging in/loading the instrument master.
  // Wait for that one-time startup before fetching the table, then leave refresh manual.
  const ready = useQuery({
    queryKey: ["arbitrage-ready"],
    queryFn: async () => {
      const s = await api<any>("/api/status");
      return !!s.login?.logged_in && (s.universe?.instruments ?? 0) > 0 && s.feeds?.nubra?.state === "streaming";
    },
    refetchInterval: (q) => q.state.data ? false : 3_000,
  });
  const query = useQuery({ queryKey: ["arbitrage"], queryFn: () => api<Result>("/api/arbitrage"),
    enabled: ready.data === true, refetchInterval: false });
  const rows = useMemo(() => (query.data?.rows ?? [])
    .filter((r) => r.symbol.includes(search.trim().toUpperCase()))
    .sort((a, b) => {
      const av = a[sort], bv = b[sort];
      if (av == null) return bv == null ? a.symbol.localeCompare(b.symbol) : 1;
      if (bv == null) return -1;
      return (ascending ? 1 : -1) * (av - bv);
    }), [query.data, search, sort, ascending]);
  const changeSort = (key: SortKey) => {
    if (key === sort) setAscending((v) => !v);
    else { setSort(key); setAscending(false); }
  };
  const SortButton = ({ label, field }: { label: string; field: SortKey }) => (
    <button className="inline-flex items-center gap-1 hover:text-ink" onClick={() => changeSort(field)}>
      {label}{sort === field && (ascending ? <ArrowUp className="h-3.5 w-3.5" /> : <ArrowDown className="h-3.5 w-3.5" />)}
    </button>
  );

  return (
    <div className="mx-auto max-w-[1500px] space-y-4">
      <header className="flex flex-wrap items-end gap-3">
        <div className="mr-auto">
          <h1 className="text-[22px] font-semibold">Arbitrage Trading</h1>
          <p className="text-[13px] text-muted">Live stock price vs nearest active futures contract · future − stock</p>
        </div>
        <label className="field flex h-[38px] items-center gap-2">
          <Search className="h-4 w-4 text-muted" />
          <input className="w-36 bg-transparent outline-none" placeholder="Find stock" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Search stock" />
        </label>
        <button className="btn-ghost h-[38px]" type="button" onClick={() => query.refetch()} disabled={query.isFetching}>
          <RefreshCw className={`h-4 w-4 ${query.isFetching ? "animate-spin" : ""}`} /> Refresh
        </button>
      </header>

      <section className="panel overflow-hidden" aria-label="Stock futures spreads">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[620px] text-[13px]">
            <thead className="bg-raised text-left text-[11px] uppercase tracking-wide text-muted">
              <tr>
                <th className="px-4 py-3">Stock name</th><th className="px-4 py-3 text-right">Price</th>
                <th className="px-4 py-3 text-right">Future price</th>
                <th className="px-4 py-3 text-right"><SortButton label="Difference (points)" field="difference_points" /></th>
                <th className="px-4 py-3 text-right"><SortButton label="Difference (%)" field="difference_pct" /></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const up = (r.difference_points ?? 0) >= 0;
                const color = r.difference_points == null ? "text-muted" : up ? "text-up" : "text-down";
                return <tr key={r.symbol} className="border-t border-line hover:bg-raised">
                  <td className="px-4 py-3 font-semibold"><Link className="hover:text-accent" to={`/chain?s=${encodeURIComponent(r.symbol)}`}>{r.symbol}</Link></td>
                  <td className="num px-4 py-3 text-right">{r.stock_price == null ? "—" : indian(r.stock_price, 2)}</td>
                  <td className="num px-4 py-3 text-right" title={r.missing ?? undefined}>{r.future_price == null ? "—" : indian(r.future_price, 2)}</td>
                  <td className={`num px-4 py-3 text-right font-semibold ${color}`} title={r.missing ?? undefined}>{r.difference_points == null ? "—" : `${r.difference_points > 0 ? "+" : ""}${indian(r.difference_points, 2)}`}</td>
                  <td className={`num px-4 py-3 text-right font-semibold ${color}`} title={r.missing ?? undefined}>{r.difference_pct == null ? "—" : `${r.difference_pct > 0 ? "+" : ""}${r.difference_pct.toFixed(3)}%`}</td>
                </tr>;
              })}
              {!rows.length && <tr><td colSpan={5} className="px-4 py-10 text-center text-muted">{!ready.data ? "Waiting for Nubra login and contract data…" : query.isLoading ? "Loading stock and futures prices…" : query.isError ? "Arbitrage data unavailable. Use Refresh to retry." : "No matching stocks available."}</td></tr>}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
