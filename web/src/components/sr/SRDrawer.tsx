/** Support / resistance events (docs/SR_SPEC.md section 3): when a level shifted, or became Strong / WTT / WTB, from the market open until now (or the replayed moment). Right-side drawer on desktop, bottom sheet on mobile. */
import { useMemo } from "react";
import { type SRCurrent, type SREvent, useSREvents } from "../../lib/sr";
import { describe, tableRows } from "../../lib/srEvents";
import { usePrefs } from "../../lib/store";
import { hms, useReplay } from "../../replay/replay";
import { EmptyState, ErrorState, Segmented, Sheet, Skeleton } from "../ui";
import { EventTypeChip, ShiftOriginChip } from "./LevelCard";

const day = (ms: number) => new Date(ms).toLocaleDateString("en-IN", { day: "2-digit", month: "short", timeZone: "Asia/Kolkata" });

const METRIC = { oi: "OI", volume: "VOL", either: "" };

/** "5": typed freely, used once it is a whole number from 1 to 20. */
function RiseInput() {
  const { srRise, set } = usePrefs();
  return (
    <label className="raised flex items-center gap-2 px-3 py-1.5 text-[12.5px] text-muted"
      title="After a shift the previous strike is still near 99% but fading, so it is ignored. It counts as WTT / WTB again only after its % has risen by this many points from its lowest value since the shift.">
      Previous strike counts again after a rise of
      <input type="number" min={1} max={20} step={1} defaultValue={srRise} aria-label="Rise of the previous strike, in % points" data-testid="sr-rise"
        onChange={(e) => { const n = Number(e.target.value); if (Number.isInteger(n) && n >= 1 && n <= 20) set({ srRise: n }); }}
        onBlur={(e) => { e.target.value = String(usePrefs.getState().srRise); }}
        className="num w-12 rounded-md border border-line bg-transparent px-1.5 py-0.5 text-right text-[13.5px] font-bold text-ink" />%
    </label>
  );
}

export function SRDrawer({ open, onClose, side, onSide, symbol, expiry, current, fmt }: {
  open: boolean; onClose: () => void; side: "S" | "R"; onSide: (s: "S" | "R") => void; symbol: string; expiry: string;
  current: SRCurrent | null | undefined; fmt: (n: number) => string;
}) {
  const rp = useReplay();
  const q = useSREvents(symbol, expiry, open);
  const rise = usePrefs((p) => p.srRise);
  const rows = useMemo(() => tableRows(q.data?.events ?? [], side, rise), [q.data, side, rise]);
  const name = side === "S" ? "Support" : "Resistance";
  const now = rows[0];
  const h = q.data?.history, started = q.data?.day_start;
  const metric = (side === "S" ? current?.support : current?.resistance)?.label;
  const weak = (e: SREvent) => e.state === "WTT" || e.state === "WTB";

  return (
    <Sheet open={open} onClose={onClose} title={`${name} events ${rp ? rp.info.date : started && day(started) !== day(Date.now()) ? day(started) : "today"} · ${symbol} ${expiry}`} wide>
      <div className="space-y-4" data-testid="sr-drawer">
        <div className="flex flex-wrap items-center gap-3">
          <Segmented label="Side" value={side} onChange={onSide} options={[{ value: "R", label: "Resistance" }, { value: "S", label: "Support" }]} />
          <span className="text-[12px] text-muted">{rp ? `From the market open to ${hms(rp.t)}` : "From the market open"}</span>
          <RiseInput />
          {h?.state === "running" && <span role="status" className="text-[12px] font-semibold text-accent">Loading changes since the market open…</span>}
          {h?.state === "error" && <span role="alert" className="text-[12px] text-down" title={h.error ?? ""}>Earlier changes could not be loaded; {rp ? "showing those since the session start." : "showing those since this chain was opened."}</span>}
        </div>

        {now && (
          <section aria-label="Current state" className="raised flex flex-wrap items-center gap-3 px-4 py-3">
            <span className="text-[13px] text-muted">Now</span>
            <span className="text-[12px] text-muted">Type</span><EventTypeChip state={now.state} />
            <span className="text-[12px] text-muted">Shift</span><ShiftOriginChip origin={now.origin} />
            <b className="num text-[18px]">{fmt(now.strike)}</b>
            <span className="text-[13px] font-semibold">{describe(now).signal}</span>
            {metric && <span className="rounded-full border border-line px-2 py-0.5 text-[11.5px] font-bold">{metric}</span>}
          </section>
        )}

        {q.isLoading ? <Skeleton rows={6} /> : q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : !rows.length ? (
          <EmptyState title={`No ${name.toLowerCase()} recorded yet`} hint="It appears with the first option chain update of the session." />
        ) : (
          <div className="overflow-x-auto rounded-xl border border-line">
            <table className="num w-full text-[12.5px]" data-testid="sr-events">
              <caption className="sr-only">{name} changes, newest first</caption>
              <thead className="bg-raised text-left font-sans text-[12.5px] text-muted">
                <tr><th className="px-2 py-2">Time</th><th className="px-2">Type</th><th className="px-2">Shift</th><th className="px-2 text-right">{name}</th><th className="px-2 text-right">Other strike</th><th className="px-2">Signal</th></tr>
              </thead>
              <tbody>
                {rows.map((e) => (
                  <tr key={`${e.ts}${e.strike}${e.state}${e.challenger}`} className="border-t border-line" data-testid="sr-event-row">
                    <td className="whitespace-nowrap px-2 py-2">{hms(e.ts)}</td>
                    <td className="px-2 py-1.5 font-sans"><EventTypeChip state={e.state} /></td>
                    <td className="px-2 py-1.5 font-sans"><ShiftOriginChip origin={e.origin} /></td>
                    <td className="px-2 text-right font-bold">{fmt(e.strike)}</td>
                    <td className="whitespace-nowrap px-2 text-right">
                      {e.state === "SHIFT" && e.prev !== null ? <span className="text-muted">from {fmt(e.prev)}</span>
                        : weak(e) && e.challenger !== null ? <><b>{fmt(e.challenger)}</b> {e.pct?.toFixed(1)}% <span className="font-sans text-[11.5px] text-muted">{METRIC[e.metric]}</span>
                          {e.challenger === e.prev && <span className="block font-sans text-[11.5px] text-muted">previous, rising again</span>}</>
                        : "—"}
                    </td>
                    <td className={`whitespace-nowrap px-2 font-sans font-semibold ${describe(e).up ? "text-up" : "text-down"}`}>{describe(e).signal}</td>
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
