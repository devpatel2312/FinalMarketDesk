/** S/R engine UI: state chips, the compact summary strip cards and the S/R Story drawer
 *  (docs/sr-engine-spec.md section 13). */
import { Bell, BellOff, Clock, History } from "lucide-react";
import { useState } from "react";
import { indian } from "../../lib/format";
import { disableNotifications, enableNotifications, fmtDur, notificationsOn, type SRCurrent, type SRSide, useSRStory } from "../../lib/sr";
import { ICONS, tokenStyle } from "../../lib/srTokens";
import { MiniLine } from "../chart/Mini";
import { ErrorState, Sheet, Skeleton } from "../ui";

const k = (v: number | null | undefined) => (v === null || v === undefined ? "—" : indian(v, v % 1 ? 2 : 0));
const t = (ms: number) => new Date(ms).toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" });

export function StateChip({ token, icon, label, level, small = false }: { token: string; icon: string; label: string; level?: number; small?: boolean }) {
  const Icon = ICONS[icon] ?? ICONS.steady;
  return (
    <span className={`inline-flex items-center gap-1 rounded-full font-bold ${small ? "px-2 py-0.5 text-[11px]" : "px-2.5 py-0.5 text-[12px]"}`} style={tokenStyle(token)}>
      <Icon className={small ? "h-3 w-3" : "h-3.5 w-3.5"} aria-hidden />
      {label}{level && level > 1 ? ` · L${level}` : ""}
    </span>
  );
}

function MicroBar({ label, pct, threshold, active }: { label: string; pct: number; threshold: number; active: boolean }) {
  return (
    <span className="flex items-center gap-1.5 text-[11px]" title={`${label}: ${pct.toFixed(1)}% of the leader`}>
      <span className="w-7 text-muted">{label}</span>
      <span className="relative h-1.5 w-16 overflow-hidden rounded-full bg-line">
        <span className={`absolute inset-y-0 left-0 rounded-full ${active ? "bg-strike" : "bg-muted/60"}`} style={{ width: `${Math.min(100, pct)}%` }} />
        <span className="absolute inset-y-0 w-px bg-ink/60" style={{ left: `${threshold}%` }} />
      </span>
      <span className="num w-10 text-right">{pct.toFixed(0)}%</span>
    </span>
  );
}

export function SideCard({ s, title, threshold, onOpen }: { s: SRSide | null; title: string; threshold: number; onOpen: () => void }) {
  if (!s) return <div className="panel grid min-h-[84px] place-items-center px-4 py-3 text-[13px] text-muted">{title}: waiting for data</div>;
  const ch = s.lean === "WTT" ? { dir: "WTT", strike: s.up_strike, pct: s.up_pct } : s.lean === "WTB" ? { dir: "WTB", strike: s.down_strike, pct: s.down_pct }
    : s.lean === "BOTH" ? { dir: "BOTH", strike: s.up_strike, pct: s.up_pct } : null;
  const trend = s.challengers.find((c) => c.strike === ch?.strike)?.trend;
  return (
    <button type="button" onClick={onOpen} className="panel flex w-full flex-col gap-1.5 px-4 py-3 text-left transition-colors hover:border-accent"
      aria-label={`${title} ${s.strike}: ${s.state.label}. Open S/R story`}>
      <span className="flex flex-wrap items-center gap-2">
        <span className="text-[13px] text-muted">{title}</span>
        <b className="num text-[17px]">{k(s.strike)}</b>
        <span className="text-[11px] uppercase text-muted">{s.leader_metric === "oi" ? "OI" : "Vol"}</span>
        <StateChip token={s.state.token} icon={s.state.icon} label={s.state.label} level={s.level} />
        {s.settling && <span className="text-[11px] text-muted">settling…</span>}
      </span>
      <span className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <span className="num text-[13px]">
          {ch ? <>{ch.dir} <b>{ch.pct.toFixed(0)}%</b> @ {k(ch.strike)}{trend && trend !== "flat" ? <span className="text-muted"> ({trend})</span> : null}</> : <span className="text-muted">no challenger ≥ {threshold}%</span>}
        </span>
        <span className="num text-[12px] text-muted">{s.distance !== null ? `${s.distance >= 0 ? "+" : ""}${k(s.distance)} from price` : ""}</span>
      </span>
      <span className="flex flex-wrap gap-x-4">
        <MicroBar label="up" pct={s.up_pct} threshold={threshold} active={s.lean === "WTT" || s.lean === "BOTH"} />
        <MicroBar label="down" pct={s.down_pct} threshold={threshold} active={s.lean === "WTB" || s.lean === "BOTH"} />
      </span>
    </button>
  );
}

export function BiasChips({ sr }: { sr: SRCurrent | null }) {
  if (!sr) return null;
  const b = sr.overall_bias;
  return (
    <span className="flex flex-wrap items-center justify-center gap-2">
      <StateChip token={b.token} icon={b.icon} label={`${b.label}${b.override ? "" : ` (${b.total > 0 ? "+" : ""}${b.total})`}`} />
      {sr.confusion.active && (
        <span className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[12px] font-bold" style={tokenStyle("confusion")}
          title={`Range-bound: no shift and no lean for ${Math.round(sr.confusion.minutes)} min`}>
          <Clock className="h-3.5 w-3.5" aria-hidden /> Confusion {sr.confusion.tier ?? ""} · {fmtDur(Math.round(sr.confusion.minutes * 60))}
        </span>
      )}
    </span>
  );
}

// ---------------------------------------------------------------- Story drawer
export function SRStoryDrawer({ open, onClose, symbol, expiry, date }: { open: boolean; onClose: () => void; symbol: string; expiry: string; date?: string | null }) {
  const q = useSRStory(symbol, expiry, date ?? null, open);
  const [notify, setNotify] = useState(notificationsOn());
  const st = q.data;
  const xFmt = (x: number) => t(x);
  return (
    <Sheet open={open} onClose={onClose} title={`S/R Story · ${symbol} ${expiry}${date ? ` · ${date}` : ""}`} wide>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <button className="btn-ghost" onClick={async () => {
          if (notify) { disableNotifications(); setNotify(false); } else setNotify(await enableNotifications());
        }}>
          {notify ? <><BellOff className="h-4 w-4" /> Turn off alerts</> : <><Bell className="h-4 w-4" /> Alert me (blood bath, rally, recovery, confusion)</>}
        </button>
      </div>
      {q.isLoading ? <Skeleton rows={6} /> : q.error ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : st && (
        <div className="space-y-6">
          <p className="raised px-4 py-3 text-[14px] leading-relaxed"><History className="mr-2 inline h-4 w-4 text-muted" aria-hidden />{st.verdict}</p>

          {(["S", "R"] as const).map((side) => (
            <section key={side}>
              <h3 className="mb-2 text-[14px] font-semibold">{side === "S" ? "Support" : "Resistance"} - state path from the previous close</h3>
              <div className="flex flex-wrap items-center gap-1.5">
                {st.state_path[side].length ? st.state_path[side].map((p, i) => (
                  <span key={i} className="flex items-center gap-1.5">
                    {i > 0 && <span className="text-muted" aria-hidden>→</span>}
                    <span className="flex flex-col items-start">
                      <StateChip small token={p.token} icon={p.icon} label={p.label} level={p.level} />
                      <span className="num mt-0.5 text-[10.5px] text-muted">{t(p.start)} · {fmtDur(p.duration_s)}{p.strike ? ` · ${k(p.strike)}` : ""}</span>
                    </span>
                  </span>
                )) : <span className="text-[13px] text-muted">No state recorded yet.</span>}
              </div>
            </section>
          ))}

          {(["S", "R"] as const).map((side) => {
            const sm = st.samples[side];
            return (
              <section key={`d${side}`}>
                <h3 className="mb-1 text-[14px] font-semibold">{side === "S" ? "Support" : "Resistance"} - leader vs challengers (% of leader)</h3>
                <MiniLine height={200} xFmt={xFmt} yFmt={(y) => `${y.toFixed(0)}%`} yDomain={[40, 105]}
                  hlines={[{ y: 100, label: "100% leader", color: "#3B7BFF" }, { y: st.threshold, label: `${st.threshold}% challenger`, color: "#E8A200" }]}
                  series={[
                    { name: "Leader", color: "#3B7BFF", points: sm.map((x) => [x.ts, x.leader_pct]) },
                    { name: "Challenger 1", color: "#F97316", points: sm.map((x) => [x.ts, x.c1_pct]) },
                    { name: "Challenger 2", color: "#A78BFA", points: sm.map((x) => [x.ts, x.c2_pct]) },
                  ]} />
              </section>
            );
          })}

          <section>
            <h3 className="mb-1 text-[14px] font-semibold">Support / resistance strike vs price</h3>
            <MiniLine height={220} step xFmt={xFmt} yFmt={(y) => k(y)} series={[
              { name: "Resistance", color: "#EF4444", points: withEnd(st.strike_steps.R, st.price) },
              { name: "Support", color: "#22C55E", points: withEnd(st.strike_steps.S, st.price) },
              { name: "Price", color: "#F59E0B", points: st.price },
            ]} />
          </section>

          <section className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Counter label="Blood bath level" value={st.counters.blood_bath_level} />
            <Counter label="Rally level" value={st.counters.rally_level} />
            <Counter label="Shifts (S / R)" value={`${st.counters.shifts.S} / ${st.counters.shifts.R}`} />
            <Counter label="Flips (S / R)" value={`${st.counters.flips.S} / ${st.counters.flips.R}`} />
            <Counter label="Confusion time" value={fmtDur(Math.round(st.counters.confusion_minutes * 60))} />
            {Object.entries(st.counters.time_in_state).sort((a, b) => b[1] - a[1]).slice(0, 3).map(([s, secs]) => (
              <Counter key={s} label={`Time in ${s.replace(/^[SR]_/, "").replace(/_/g, " ").toLowerCase()}`} value={fmtDur(secs)} />
            ))}
          </section>

          <section>
            <h3 className="mb-2 text-[14px] font-semibold">Events</h3>
            <div className="max-h-72 overflow-y-auto rounded-xl border border-line">
              <table className="num w-full text-[12.5px]">
                <thead className="sticky top-0 bg-raised text-muted"><tr><th className="px-2 py-1.5 text-left">Time</th><th className="px-2 text-left">Side</th>
                  <th className="px-2 text-left">Event</th><th className="px-2 text-right">Strike</th><th className="px-2 text-left font-sans">Detail</th></tr></thead>
                <tbody>
                  {[...st.events].reverse().map((e, i) => (
                    <tr key={i} className="border-t border-line">
                      <td className="px-2 py-1">{t(e.ts)}</td><td className="px-2">{e.side === "S" ? "Sup" : e.side === "R" ? "Res" : "Both"}</td>
                      <td className="px-2 font-sans">{e.kind.replace(/_/g, " ").toLowerCase()}</td>
                      <td className="px-2 text-right">{k(e.strike)}</td><td className="px-2 font-sans text-muted">{e.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}
    </Sheet>
  );
}

function Counter({ label, value }: { label: string; value: number | string }) {
  return <div className="raised px-3 py-2"><div className="text-[11.5px] text-muted">{label}</div><div className="num text-[17px] font-semibold">{value}</div></div>;
}

/** extend a strike step series to the latest price timestamp so the last level is drawn to "now" */
function withEnd(steps: [number, number][], price: [number, number][]): [number, number][] {
  if (!steps.length) return [];
  const last = price.length ? price[price.length - 1][0] : steps[steps.length - 1][0];
  return [...steps, [Math.max(last, steps[steps.length - 1][0]), steps[steps.length - 1][1]]];
}
