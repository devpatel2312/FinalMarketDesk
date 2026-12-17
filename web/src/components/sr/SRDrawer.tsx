/** Support / resistance events (docs/SR_SPEC.md section 3): when the level strike, its state (Strong / WTT / WTB) or the
 *  challenging strike changed, from the previous close until now (or the replayed moment). Right-side drawer on desktop, bottom sheet on mobile. */
import { useMemo } from "react";
import { type SRCurrent, type SREvent, useSREvents } from "../../lib/sr";
import { hms, useReplay } from "../../replay/replay";
import { EmptyState, ErrorState, Segmented, Sheet, Skeleton } from "../ui";
import { StateChip } from "./LevelCard";

const day = (ms: number) => new Date(ms).toLocaleDateString("en-IN", { day: "2-digit", month: "short", timeZone: "Asia/Kolkata" });

/** One side's changes, newest first. */
export const tableRows = (events: SREvent[], side: "S" | "R"): SREvent[] => events.filter((e) => e.side === side).sort((a, b) => b.ts - a.ts);

export function SRDrawer({ open, onClose, side, onSide, symbol, expiry, current, fmt }: {
  open: boolean; onClose: () => void; side: "S" | "R"; onSide: (s: "S" | "R") => void; symbol: string; expiry: string;
  current: SRCurrent | null | undefined; fmt: (n: number) => string;
}) {
  const rp = useReplay();
  const q = useSREvents(symbol, expiry, open);
  const rows = useMemo(() => tableRows(q.data?.events ?? [], side), [q.data, side]);
  const name = side === "S" ? "Support" : "Resistance";
  const now = rows[0];
  const h = q.data?.history;
  const metric = (side === "S" ? current?.support : current?.resistance)?.label;
  const chip = (e: SREvent) => <StateChip code={`${e.side}_${e.state}`} />;

  return (
    <Sheet open={open} onClose={onClose} title={`${name} events ${rp ? rp.info.date : "today"} · ${symbol} ${expiry}`} wide>
      <div className="space-y-4" data-testid="sr-drawer">
        <div className="flex flex-wrap items-center gap-3">
          <Segmented label="Side" value={side} onChange={onSide} options={[{ value: "R", label: "Resistance" }, { value: "S", label: "Support" }]} />
          <span className="text-[12px] text-muted">{rp ? `From the previous close to ${hms(rp.t)}` : "From the previous close until now"}</span>
          {h?.state === "running" && <span role="status" className="text-[12px] font-semibold text-accent">Loading changes since the previous close…</span>}
          {h?.state === "error" && <span role="alert" className="text-[12px] text-down" title={h.error ?? ""}>Earlier changes could not be loaded; {rp ? "showing those since the session start." : "showing those since this chain was opened."}</span>}
        </div>

        {now && (
          <section aria-label="Current state" className="raised flex flex-wrap items-center gap-3 px-4 py-3">
            <span className="text-[13px] text-muted">Now</span>
            {chip(now)}
            <b className="num text-[18px]">{fmt(now.strike)}</b>
            {metric && <span className="rounded-full border border-line px-2 py-0.5 text-[11.5px] font-bold">{metric}</span>}
          </section>
        )}

        {q.isLoading ? <Skeleton rows={6} /> : q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : !rows.length ? (
          <EmptyState title={`No ${name.toLowerCase()} recorded yet`} hint="It appears with the first option chain update of the session." />
        ) : (
          <div className="overflow-x-auto rounded-xl border border-line">
            <table className="num w-full text-[13.5px]" data-testid="sr-events">
              <caption className="sr-only">{name} changes, newest first</caption>
              <thead className="bg-raised text-left font-sans text-[12.5px] text-muted">
                <tr><th className="px-3 py-2">Time</th><th className="px-3 text-right">{name}</th><th className="px-3">State</th><th className="px-3 text-right">Challenger</th><th className="px-3 text-right">%</th></tr>
              </thead>
              <tbody>
                {rows.map((e) => (
                  <tr key={`${e.ts}${e.strike}${e.state}`} className="border-t border-line" data-testid="sr-event-row">
                    <td className="whitespace-nowrap px-3 py-2">{e.previous_close ? <>{day(e.ts)} {hms(e.ts).slice(0, 5)}<span className="block font-sans text-[11.5px] text-muted">Previous close</span></> : hms(e.ts)}</td>
                    <td className="px-3 text-right font-bold">{fmt(e.strike)}</td>
                    <td className="px-3 font-sans">{chip(e)}</td>
                    <td className={`px-3 text-right ${e.state === "STRONG" ? "text-muted" : ""}`}>{e.challenger === null ? "—" : fmt(e.challenger)}</td>
                    <td className={`px-3 text-right ${e.state === "STRONG" ? "text-muted" : "font-bold"}`}>{e.pct === null ? "—" : `${e.pct.toFixed(1)}%`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </Sheet>
  );
}
