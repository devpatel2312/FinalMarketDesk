/** Futures row, shown after the Futures button is clicked: prices are requested once, then on Refresh. The index/spot reference, then one chip per active future
 *  (current / next / far month). Fixed-width chips with
 *  tabular figures so nothing jumps; one horizontally scrollable row on phones. A chip whose price is
 *  missing still shows, with "--" and a tooltip giving the reason. */
import { RefreshCw } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { chipView, reasonText, signed, signedPct, type Grouping, useFuturesSummary } from "../lib/futures";
import { timeIST } from "../lib/format";
import { fmtNum } from "./chain/ChainTable";

const TONE = { up: "text-up", down: "text-down", flat: "text-muted", none: "text-muted" } as const;

export function FuturesRow({ symbol, grouping }: { symbol: string; grouping: Grouping }) {
  const q = useFuturesSummary(symbol);
  const nav = useNavigate();
  const d = q.data;
  const decimals = 2;
  return (
    <div className="-mx-3 mb-3 overflow-x-auto px-3 pb-1 md:mx-0 md:px-0 [scrollbar-width:thin]" data-testid="futures-row"
      role="region" aria-label={`${symbol} futures`}>
      <div className="flex w-max gap-2" role="list">
        {/* the reference the difference is measured against (MCX commodities have no index) */}
        {d?.spot !== null && <div role="listitem" className="raised flex w-[150px] shrink-0 flex-col justify-center gap-0.5 px-3 py-2" data-testid="futures-spot"
          title={d?.spot?.price == null ? reasonText(d?.spot?.missing) : `Index ${d?.spot?.id}`}>
          <span className="text-[11.5px] font-bold uppercase tracking-wide text-muted">{symbol} {d?.spot?.kind === "stock" ? "spot" : "index"}</span>
          <b className="num text-[15px]">{d?.spot?.price == null ? "--" : fmtNum(d.spot.price, decimals, grouping)}</b>
          <span className={`num text-[11.5px] ${d?.spot?.change == null ? "text-muted" : d.spot.change >= 0 ? "text-up" : "text-down"}`}>
            {d?.spot?.change == null ? "--" : `${signed(d.spot.change, decimals, grouping)} (${signedPct(d.spot.change_pct)})`}
          </span>
        </div>}

        {q.isLoading && Array.from({ length: 3 }, (_, i) => <div key={i} className="skeleton h-[74px] w-[214px] shrink-0" />)}
        {q.isError && !d && (
          <button type="button" role="listitem" className="raised w-[214px] shrink-0 px-3 py-2 text-left text-[12.5px] text-muted"
            onClick={() => q.refetch()} title={String(q.error)}>
            Futures unavailable - tap to retry
          </button>
        )}

        {d?.futures.map((f) => {
          const v = chipView(f, grouping, decimals);
          const edge = v.tone === "up" ? "var(--up)" : v.tone === "down" ? "var(--down)" : "var(--line)";
          return (
            <button key={f.id} type="button" role="listitem" data-testid="future-chip" data-id={f.id} data-tone={v.tone}
              data-basis={f.basis_points ?? ""} data-missing={f.missing ?? ""}
              onClick={() => nav(`/compare?${new URLSearchParams({ s: [f.id, d.spot?.id].filter(Boolean).join(","), ov: "diff", range: "today", tf: "1m" })}`)}
              className="raised flex w-[214px] shrink-0 flex-col gap-0.5 px-3 py-2 text-left transition-colors hover:border-accent focus-visible:border-accent"
              style={{ borderLeft: `4px solid ${edge}` }}
              aria-label={`${f.label} ${v.price}, change ${v.change}, difference vs index ${v.basis} ${v.basisPct}, ${v.dte}. Open compare chart`}>
              <span className="flex items-center justify-between gap-2">
                <span className="text-[12px] font-bold tracking-wide">{v.label}</span>
                <span className="num text-[11px] text-muted" title={f.expiry ? `Expiry ${f.expiry}` : "No expiry"}>{v.dte}</span>
              </span>
              <span className="flex items-baseline justify-between gap-2">
                <b className="num text-[15px]" title={v.priceTitle} data-testid="future-price">{v.price}</b>
                <span className={`num text-[11.5px] ${TONE[v.changeTone]}`} title={f.change === null ? reasonText(f.missing) || "No previous close yet" : "Day change"}>{v.change}</span>
              </span>
              <span className={`num flex items-baseline justify-between gap-2 text-[12.5px] font-semibold ${TONE[v.tone]}`} title={v.basisTitle} data-testid="future-basis">
                <span><span className="font-sans text-[11px] font-medium text-muted">Diff </span>{v.basis}</span>
                <span>{v.basisPct}</span>
              </span>
            </button>
          );
        })}
        {d && d.futures.length === 0 && (
          <div role="listitem" className="raised flex w-[214px] shrink-0 items-center px-3 py-2 text-[12.5px] text-muted">No futures listed for {symbol}</div>
        )}
        {d && (
          <button type="button" disabled={q.isFetching} onClick={() => q.refetch()} aria-label="Refresh futures prices"
            className="raised flex shrink-0 flex-col items-center justify-center gap-1 px-3 py-2 text-[11.5px] text-muted hover:text-ink">
            <RefreshCw className={`h-4 w-4 ${q.isFetching ? "animate-spin" : ""}`} aria-hidden />
            <span role="status">{q.isFetching ? "Loading…" : q.isError ? "Failed, retry" : `at ${timeIST(d.server_ts)}`}</span>
          </button>
        )}
      </div>
    </div>
  );
}
