/** /debug/futures - the futures instrument keys the recorder resolved, whether each is subscribed,
 *  its Nubra ref id and the time of its last tick (GET /api/futures/debug, refreshed every 2 s). */
import { useQuery } from "@tanstack/react-query";
import { ErrorState, PageTitle, Skeleton } from "../components/ui";
import { api } from "../lib/api";

type Row = { id: string; kind: string; source: string; ref_id: number | null; expiry: string | null; subscribed: boolean;
  depth_levels: number; ltp: number | null; last_tick_ts: number | null };
type Group = { group: string; symbol: string; spot: Row | null; futures: Row[] };
type Debug = { server_ts: number; india_open: boolean; mock: boolean; futures_expiries: number; groups: Group[] };

const T = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

function age(ts: number | null, now: number) {
  if (!ts) return "never";
  const s = Math.max(0, Math.round((now - ts) / 1000));
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : `${Math.round(s / 3600)}h ago`;
}

function Line({ r, now, spot, mock }: { r: Row; now: number; spot?: boolean; mock: boolean }) {
  const stale = !r.last_tick_ts;
  return (
    <tr className="border-t border-line" data-testid="debug-future-row" data-id={r.id}>
      <td className="num py-1.5 pr-3 text-[12.5px]">{spot ? <span className="text-muted">{r.id}</span> : r.id}</td>
      <td className="pr-3 text-[12.5px] text-muted">{r.kind}</td>
      <td className="num pr-3 text-[12.5px]">{r.ref_id ?? (r.source !== "nubra" ? "-" : mock ? <span className="text-muted">n/a (mock)</span> : <span className="text-down">missing</span>)}</td>
      <td className="pr-3 text-[12.5px]">{r.subscribed ? <span className="text-up">yes</span> : <span className="font-semibold text-down">NOT SUBSCRIBED</span>}</td>
      <td className="num pr-3 text-right text-[12.5px]">{r.ltp ?? "--"}</td>
      <td className={`num pr-3 text-[12.5px] ${stale ? "text-down" : ""}`}>{r.last_tick_ts ? T.format(new Date(r.last_tick_ts)) : "--"}</td>
      <td className={`num text-[12.5px] ${stale ? "text-down" : "text-muted"}`}>{age(r.last_tick_ts, now)}</td>
    </tr>
  );
}

export default function DebugFutures() {
  const q = useQuery({ queryKey: ["futures-debug"], queryFn: () => api<Debug>("/api/futures/debug"), refetchInterval: 2000 });
  if (q.isError) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  if (!q.data) return <Skeleton rows={8} />;
  const d = q.data;
  const groups = ["index", "crypto", "stock"] as const;
  return (
    <div>
      <PageTitle>Debug: futures</PageTitle>
      <p className="mb-4 text-[13px] text-muted">
        Resolved futures instrument keys ({d.futures_expiries} dated expiries per symbol), subscription status and last tick.
        India market {d.india_open ? "open" : "closed"}. A future that is not subscribed, or has no Nubra ref id, gets no ticks.
      </p>
      {groups.map((g) => (
        <section key={g} className="panel mb-4 overflow-x-auto p-4">
          <h2 className="mb-2 text-[15px] font-semibold capitalize">{g === "stock" ? "Stocks (Nifty 50 + Bank Nifty)" : g === "index" ? "Indices" : "Crypto"}</h2>
          <table className="w-full min-w-[760px] text-left">
            <thead><tr className="text-[11.5px] uppercase tracking-wide text-muted">
              <th className="pb-1">Instrument key</th><th>Kind</th><th>Ref id</th><th>Subscribed</th><th className="pr-3 text-right">LTP</th><th className="pr-3">Last tick (IST)</th><th>Age</th>
            </tr></thead>
            {d.groups.filter((x) => x.group === g).map((x) => (
              <tbody key={x.symbol} data-testid="debug-futures-symbol" data-symbol={x.symbol}>
                <tr><td colSpan={7} className="pt-3 text-[13px] font-bold">{x.symbol}
                  {x.futures.length === 0 && <span className="ml-2 font-normal text-down">no futures found in the instrument master</span>}</td></tr>
                {x.spot && <Line r={x.spot} now={d.server_ts} spot mock={d.mock} />}
                {x.futures.map((r) => <Line key={r.id} r={r} now={d.server_ts} mock={d.mock} />)}
              </tbody>
            ))}
          </table>
        </section>
      ))}
    </div>
  );
}
