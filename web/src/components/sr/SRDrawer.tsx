/** S/R history drawer (docs/SR_SPEC.md section 3): how the support or resistance state changed from
 *  the previous close until now (or on a past recorded day). Right-side drawer on desktop, bottom
 *  sheet on mobile (ui.Sheet). */
import { hms as hmsIst, useReplay } from "../../replay/replay";
import { useMemo } from "react";
import { fmtDur, type SRCurrent, type SREvent, useSRStory } from "../../lib/sr";
import { STATES } from "../../lib/states";
import { EmptyState, ErrorState, Segmented, Sheet, Skeleton } from "../ui";
import { StateChip } from "./LevelCard";

const IST_TIME = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const IST_HM = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false });
export const hms = (ms: number) => IST_TIME.format(new Date(ms));
const hm = (ms: number) => IST_HM.format(new Date(ms));
const METRIC: Record<string, string> = { oi: "OI", volume: "VOL", "oi+vol": "OI+VOL" };

export function eventName(e: SREvent, threshold: number): string {
  switch (e.kind) {
    case "BASELINE": return e.reason === "prev_close" ? "Previous-close baseline" : "Baseline (first update)";
    case "LEADER_CHANGE": return e.state_code.endsWith("SHIFT_UP") ? "Shift up (bottom to top)" : "Shift down (top to bottom)";
    case "RETAKE": return "Retake (previous level back)";
    case "LEAN_CHANGE": return `Lean change → ${e.lean}`;
    case "CHALLENGER_ENTER": return `Challenger reached ${threshold}%`;
    case "CHALLENGER_EXIT": return `Challenger fell below ${threshold}%`;
    default: return e.kind.replace(/_/g, " ").toLowerCase();
  }
}

/** Challenger strike + % for a row, or null. */
export function eventChallenger(e: SREvent): { strike: number; pct: number | null } | null {
  if (e.kind === "CHALLENGER_EXIT") {
    const k = parseFloat(e.reason);
    return Number.isFinite(k) ? { strike: k, pct: null } : null;
  }
  const up = e.up_strike !== null && e.up_strike !== undefined ? { strike: e.up_strike, pct: e.up_pct } : null;
  const dn = e.down_strike !== null && e.down_strike !== undefined ? { strike: e.down_strike, pct: e.down_pct } : null;
  if (e.kind === "CHALLENGER_ENTER") return up ?? dn;
  if (e.lean === "WTT") return up;
  if (e.lean === "WTB") return dn;
  return null;
}

export function metricValue(e: SREvent): number {
  return e.metric_used === "volume" ? e.volume : e.oi;
}

/** Rows for the table: baseline pinned first, then the other events newest first. */
export function tableRows(events: SREvent[], side: "S" | "R"): { baseline: SREvent | null; rest: SREvent[] } {
  const mine = events.filter((e) => e.side === side);
  const baseline = mine.find((e) => e.kind === "BASELINE") ?? null;
  const rest = mine.filter((e) => e !== baseline).sort((a, b) => b.ts - a.ts);
  return { baseline, rest };
}

export function SRDrawer({ open, onClose, side, onSide, symbol, expiry, current, fmt }: {
  open: boolean; onClose: () => void; side: "S" | "R"; onSide: (s: "S" | "R") => void; symbol: string; expiry: string;
  current: SRCurrent | null | undefined; fmt: (n: number) => string;
}) {
  const rp = useReplay();
  const q = useSRStory(symbol, expiry, open);
  const st = q.data;
  const name = side === "S" ? "Support" : "Resistance";
  const rows = useMemo(() => (st ? tableRows(st.events, side) : { baseline: null, rest: [] }), [st, side]);
  const path = st?.state_path[side] ?? [];
  const live = side === "S" ? current?.support : current?.resistance;
  const lastPath = path[path.length - 1];
  const curCode = live?.state?.code ?? lastPath?.state;
  const curStrike = live?.strike ?? lastPath?.strike ?? null;
  const curMetric = live?.label ?? (rows.rest[0] ?? rows.baseline ? METRIC[(rows.rest[0] ?? rows.baseline)!.metric_used] : null);
  const title = `${name} history ${rp ? rp.info.date : "today"} · ${symbol} ${expiry}`;

  return (
    <Sheet open={open} onClose={onClose} title={title} wide>
      <div className="space-y-5" data-testid="sr-drawer">
        <div className="flex flex-wrap items-center gap-3">
          <Segmented label="Side" value={side} onChange={onSide} options={[{ value: "R", label: "Resistance" }, { value: "S", label: "Support" }]} />
          <span className="text-[12px] text-muted">{rp ? `From the session start to ${hmsIst(rp.t)}` : "Since the app started today (not stored)"}</span>
        </div>

        {/* 1. current state */}
        <section aria-label="Current state" className="raised flex flex-wrap items-center gap-3 px-4 py-3">
          <span className="text-[13px] text-muted">Now</span>
          {curCode ? <StateChip code={curCode} /> : <span className="text-muted">—</span>}
          <b className="num text-[18px]">{curStrike !== null ? fmt(curStrike) : "—"}</b>
          {curMetric && <span className="rounded-full border border-line px-2 py-0.5 text-[11.5px] font-bold">{curMetric}</span>}
        </section>

        {q.isLoading ? <Skeleton rows={6} /> : q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> :
          !st || (!rows.baseline && !rows.rest.length) ? (
            <EmptyState title="No support/resistance recorded for this day" hint="Pick another date, or wait for the first update after the market opens." />
          ) : (
            <>
              {/* 2. state path */}
              <section aria-label="State path">
                <h3 className="mb-2 text-[14px] font-semibold">State path</h3>
                <ol className="flex flex-wrap items-start gap-1.5" data-testid="sr-path">
                  {path.map((p, i) => (
                    <li key={i} className="flex items-start gap-1.5">
                      {i > 0 && <span className="mt-1 text-muted" aria-hidden>›</span>}
                      <span className="flex flex-col items-start">
                        <StateChip code={p.state} />
                        <span className="num mt-0.5 text-[11px] text-muted">
                          {hm(p.start)}–{i === path.length - 1 ? "now" : hm(p.end)} · {fmtDur(p.duration_s)}{p.strike !== null ? ` · ${fmt(p.strike)}` : ""}
                        </span>
                      </span>
                    </li>
                  ))}
                </ol>
                {!rows.rest.some((e) => e.kind === "LEADER_CHANGE" || e.kind === "LEAN_CHANGE" || e.kind === "RETAKE") && (
                  <p className="mt-2 text-[13px] text-muted" data-testid="sr-no-change">{rp ? "No change up to this moment." : "No change since the app started today."}</p>
                )}
              </section>

              {/* 3. events */}
              <section aria-label="Events">
                <h3 className="mb-2 text-[14px] font-semibold">Events</h3>
                <div className="max-h-[340px] overflow-auto rounded-xl border border-line">
                  <table className="num w-full min-w-[640px] text-[12.5px]" data-testid="sr-events">
                    <thead className="sticky top-0 bg-raised text-left text-muted">
                      <tr><th className="px-2 py-1.5">Time</th><th className="px-2 font-sans">Event</th><th className="px-2 text-right">Strike</th>
                        <th className="px-2 text-right">Value</th><th className="px-2 font-sans">State</th><th className="px-2">Challenger</th><th className="px-2 text-right">Price</th></tr>
                    </thead>
                    <tbody>
                      {[rows.baseline, ...rows.rest].filter(Boolean).map((e, i) => {
                        const ev = e!;
                        const ch = eventChallenger(ev);
                        return (
                          <tr key={i} className={`border-t border-line ${ev.kind === "BASELINE" ? "bg-raised" : ""}`} data-testid="sr-event-row" data-kind={ev.kind}>
                            <td className="px-2 py-1.5">{hms(ev.ts)}</td>
                            <td className="px-2 font-sans">{eventName(ev, st.threshold)}</td>
                            <td className="px-2 text-right">{ev.strike !== null ? fmt(ev.strike) : "—"}</td>
                            <td className="px-2 text-right">{fmt(metricValue(ev))} <span className="text-[10.5px] text-muted">{METRIC[ev.metric_used] ?? ""}</span></td>
                            <td className="px-2">{STATES[ev.state_code] ? <StateChip code={ev.state_code} /> : "—"}</td>
                            <td className="px-2">{ch ? `${fmt(ch.strike)}${ch.pct !== null ? ` · ${ch.pct.toFixed(0)}%` : ""}` : "—"}</td>
                            <td className="px-2 text-right">{ev.price !== null ? fmt(ev.price) : "—"}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </section>
            </>
          )}
      </div>
    </Sheet>
  );
}
