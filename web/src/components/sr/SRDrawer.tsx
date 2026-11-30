/** S/R history drawer (docs/SR_SPEC.md section 3): how the support or resistance state changed from
 *  the previous close until now (or on a past recorded day). Right-side drawer on desktop, bottom
 *  sheet on mobile (ui.Sheet). */
import { useMemo, useState } from "react";
import { fmtDur, type SRCurrent, type SREvent, type SRStory, useSRStory } from "../../lib/sr";
import { STATES } from "../../lib/states";
import { MiniLine } from "../chart/Mini";
import { EmptyState, ErrorState, Segmented, Sheet, Skeleton } from "../ui";
import { StateChip } from "./LevelCard";

const IST_TIME = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const IST_HM = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false });
export const hms = (ms: number) => IST_TIME.format(new Date(ms));
const hm = (ms: number) => IST_HM.format(new Date(ms));
const todayIST = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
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

function StepChart({ story, side, fmt }: { story: SRStory; side: "S" | "R"; fmt: (n: number) => string }) {
  const [hover, setHover] = useState<number | null>(null);
  const steps = story.strike_steps[side];
  const price = story.price;
  const events = story.events.filter((e) => e.side === side && e.kind !== "BASELINE" && e.strike !== null);
  const W = 640, H = 220, pad = { l: 60, r: 12, t: 14, b: 26 };
  const end = Math.max(price[price.length - 1]?.[0] ?? 0, steps[steps.length - 1]?.[0] ?? 0,
    ...events.map((e) => e.ts));
  if (!steps.length) return <div className="grid h-32 place-items-center text-sm text-muted">No level recorded yet</div>;
  const t0 = steps[0][0], t1 = Math.max(end, t0 + 1);
  const ys = [...steps.map((s) => s[1]), ...price.map((p) => p[1])];
  const y0 = Math.min(...ys), y1 = Math.max(...ys);
  const pr = (y1 - y0) || 1;
  const X = (t: number) => pad.l + ((t - t0) / (t1 - t0)) * (W - pad.l - pad.r);
  const Y = (v: number) => H - pad.b - ((v - (y0 - pr * 0.08)) / (pr * 1.16)) * (H - pad.t - pad.b);
  const levelAt = (t: number) => { let v = steps[0][1]; for (const [ts, k] of steps) if (ts <= t) v = k; return v; };
  const priceAt = (t: number) => { let v: number | null = null; for (const [ts, p] of price) if (ts <= t) v = p; return v; };
  const stepPath = steps.map(([t, k], i) => (i ? `H${X(t)}V${Y(k)}` : `M${X(t)},${Y(k)}`)).join("") + `H${X(t1)}`;
  const pricePath = price.map(([t, p], i) => `${i ? "L" : "M"}${X(t)},${Y(p)}`).join("");
  const colour = side === "S" ? "#16A34A" : "#DC2626";
  return (
    <div className="relative">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full touch-none" role="img" aria-label="Level strike and price over time"
        onPointerMove={(ev) => {
          const r = (ev.currentTarget as SVGSVGElement).getBoundingClientRect();
          const x = ((ev.clientX - r.left) / r.width) * W;
          if (x >= pad.l && x <= W - pad.r) setHover(t0 + ((x - pad.l) / (W - pad.l - pad.r)) * (t1 - t0));
        }} onPointerLeave={() => setHover(null)}>
        {[y0, (y0 + y1) / 2, y1].map((v, i) => (
          <g key={i}><line x1={pad.l} x2={W - pad.r} y1={Y(v)} y2={Y(v)} stroke="var(--line)" />
            <text x={pad.l - 6} y={Y(v) + 4} textAnchor="end" fontSize="11" fill="var(--muted)">{fmt(v)}</text></g>
        ))}
        {pricePath && <path d={pricePath} fill="none" stroke="#F59E0B" strokeWidth="1.5" />}
        <path d={stepPath} fill="none" stroke={colour} strokeWidth="2.5" />
        {events.map((e, i) => (
          <circle key={i} cx={X(e.ts)} cy={Y(e.strike!)} r={e.kind === "LEADER_CHANGE" || e.kind === "RETAKE" ? 5 : 3.5}
            fill={STATES[e.state_code] ? `var(--surface)` : colour} stroke={colour} strokeWidth="2">
            <title>{`${hms(e.ts)} · ${eventName(e, story.threshold)} · ${fmt(e.strike!)}`}</title>
          </circle>
        ))}
        {hover !== null && <line x1={X(hover)} x2={X(hover)} y1={pad.t} y2={H - pad.b} stroke="var(--muted)" strokeDasharray="3 3" />}
        <text x={pad.l} y={H - 8} fontSize="11" fill="var(--muted)">{hm(t0)}</text>
        <text x={W - pad.r} y={H - 8} fontSize="11" textAnchor="end" fill="var(--muted)">{hm(t1)}</text>
        <g transform={`translate(${pad.l + 6}, ${pad.t})`}>
          <rect width="10" height="3" y="4" fill={colour} /><text x="14" y="9" fontSize="11" fill="var(--text)">{side === "S" ? "Support" : "Resistance"} strike</text>
          <rect x="130" width="10" height="3" y="4" fill="#F59E0B" /><text x="144" y="9" fontSize="11" fill="var(--text)">Price</text>
        </g>
      </svg>
      {hover !== null && (
        <div className="num pointer-events-none absolute right-2 top-1 rounded-md border border-line bg-surface px-2 py-1 text-[11.5px] shadow" data-testid="sr-step-tooltip">
          {hms(hover)} · level {fmt(levelAt(hover))}{priceAt(hover) !== null ? ` · price ${fmt(priceAt(hover)!)}` : ""}
        </div>
      )}
    </div>
  );
}

export function SRDrawer({ open, onClose, side, onSide, symbol, expiry, scenario, current, fmt }: {
  open: boolean; onClose: () => void; side: "S" | "R"; onSide: (s: "S" | "R") => void; symbol: string; expiry: string;
  scenario: boolean; current: SRCurrent | null | undefined; fmt: (n: number) => string;
}) {
  const [date, setDate] = useState(todayIST());
  const isToday = date === todayIST();
  const q = useSRStory(symbol, expiry, isToday ? null : date, open, scenario);
  const st = q.data;
  const name = side === "S" ? "Support" : "Resistance";
  const rows = useMemo(() => (st ? tableRows(st.events, side) : { baseline: null, rest: [] }), [st, side]);
  const path = st?.state_path[side] ?? [];
  const live = isToday ? (side === "S" ? current?.support : current?.resistance) : null;
  const lastPath = path[path.length - 1];
  const curCode = live?.state?.code ?? lastPath?.state;
  const curStrike = live?.strike ?? lastPath?.strike ?? null;
  const curMetric = live?.label ?? (rows.rest[0] ?? rows.baseline ? METRIC[(rows.rest[0] ?? rows.baseline)!.metric_used] : null);
  const samples = st?.samples[side] ?? [];
  const title = scenario ? `${name} history · scenario player (demo)` : `${name} history · ${symbol} ${expiry}`;

  return (
    <Sheet open={open} onClose={onClose} title={title} wide>
      <div className="space-y-5" data-testid="sr-drawer">
        <div className="flex flex-wrap items-center gap-3">
          <Segmented label="Side" value={side} onChange={onSide} options={[{ value: "R", label: "Resistance" }, { value: "S", label: "Support" }]} />
          <label className="flex items-center gap-2 text-[13px] text-muted">Date
            <input type="date" className="field" value={date} max={todayIST()} disabled={scenario}
              onChange={(e) => e.target.value && setDate(e.target.value)} aria-label="Recorded day" />
          </label>
          {scenario && <span className="text-[12px] text-muted">Scenario: today only</span>}
        </div>

        {/* 1. current state */}
        <section aria-label="Current state" className="raised flex flex-wrap items-center gap-3 px-4 py-3">
          <span className="text-[13px] text-muted">{isToday ? "Now" : `End of ${date}`}</span>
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
                <h3 className="mb-2 text-[14px] font-semibold">State path from the previous close</h3>
                <ol className="flex flex-wrap items-start gap-1.5" data-testid="sr-path">
                  {path.map((p, i) => (
                    <li key={i} className="flex items-start gap-1.5">
                      {i > 0 && <span className="mt-1 text-muted" aria-hidden>›</span>}
                      <span className="flex flex-col items-start">
                        <StateChip code={p.state} />
                        <span className="num mt-0.5 text-[11px] text-muted">
                          {hm(p.start)}–{i === path.length - 1 && isToday ? "now" : hm(p.end)} · {fmtDur(p.duration_s)}{p.strike !== null ? ` · ${fmt(p.strike)}` : ""}
                        </span>
                      </span>
                    </li>
                  ))}
                </ol>
                {!rows.rest.some((e) => e.kind === "LEADER_CHANGE" || e.kind === "LEAN_CHANGE" || e.kind === "RETAKE") && (
                  <p className="mt-2 text-[13px] text-muted" data-testid="sr-no-change">No change since previous close.</p>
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

              {/* 4. step chart */}
              <section aria-label="Level strike over time">
                <h3 className="mb-1 text-[14px] font-semibold">Level strike vs price</h3>
                <StepChart story={st} side={side} fmt={fmt} />
              </section>

              {/* 5. challenger % chart */}
              <section aria-label="Challengers over time">
                <h3 className="mb-1 text-[14px] font-semibold">Level and top challengers (% of the level)</h3>
                <MiniLine height={200} xFmt={(x) => hm(x)} yFmt={(y) => `${y.toFixed(0)}%`} yDomain={[0, 110]}
                  hlines={[{ y: 100, label: "100%", color: "#3B7BFF" }, { y: st.threshold, label: `${st.threshold}%`, color: "#E8A200" }]}
                  series={[
                    { name: "Level", color: side === "S" ? "#16A34A" : "#DC2626", points: samples.map((x) => [x.ts, x.leader_pct]) },
                    { name: "Challenger 1", color: "#F97316", points: samples.map((x) => [x.ts, x.c1_pct]) },
                    { name: "Challenger 2", color: "#A78BFA", points: samples.map((x) => [x.ts, x.c2_pct]) },
                  ]} />
                <p className="mt-1 text-[11.5px] text-muted">Sampled every {scenario ? "2" : "30"} seconds.</p>
              </section>
            </>
          )}
      </div>
    </Sheet>
  );
}
