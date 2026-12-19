// "What happened inside this candle?" card: hover its bar in the delta pane (desktop) or tap it (phone).
// Price ladder of the candle's footprint - BID · SELL | ASK · BUY - with a mini candle, the buy / sell totals and
// the verdict. Only prices that actually traded are listed.
import { X } from "lucide-react";
import { useEffect, useState } from "react";
import { compactIndian } from "../lib/format";
import { compact, type OrderFlowState } from "./state";
import type { CandleProfile, ChartCandle, OfConfig } from "./types";

const MIN_TRADED = 0.005;
const MAX_ROWS = 16;

export interface CardRow { price: number; sell: number; buy: number; imb: "bull" | "bear" | null; poc: boolean }

/** Traded rows of a candle, highest price first (at most MAX_ROWS around the POC). */
export function cardRows(c: ChartCandle): CardRow[] {
  const all = Object.entries(c.cells ?? {})
    .map(([k, v]) => ({ price: parseFloat(k), sell: v.bear, buy: v.bull, imb: v.imb, poc: c.poc != null && Math.abs(c.poc - parseFloat(k)) < 1e-6 }))
    .filter((r) => r.sell >= MIN_TRADED || r.buy >= MIN_TRADED)
    .sort((a, b) => b.price - a.price);
  if (all.length <= MAX_ROWS) return all;
  const p = Math.max(0, all.findIndex((r) => r.poc));
  const from = Math.max(0, Math.min(all.length - MAX_ROWS, p - Math.floor(MAX_ROWS / 2)));
  return all.slice(from, from + MAX_ROWS);
}

/** Delta weighted OI gained during the candle: every OI change x |delta|, puts and calls, and puts minus calls. */
export function gainedOi(p: CandleProfile | undefined): { pe: number; ce: number; net: number } | null {
  const pe = p?.PE.oi.change_dw, ce = p?.CE.oi.change_dw;
  return pe === undefined || ce === undefined ? null : { pe, ce, net: pe - ce };
}
const signed = (v: number) => `${v > 0 ? "+" : ""}${compactIndian(Math.round(v))}`;

const VERDICT: Record<string, { label: string; tone: "up" | "down" | "warn" | "flat" }> = {
  "BUYERS PUSH": { label: "Buyers push", tone: "up" }, "SELLERS PUSH": { label: "Sellers push", tone: "down" },
  ABSORPTION: { label: "Absorption", tone: "warn" }, BALANCED: { label: "Balanced", tone: "flat" },
};

export function CandleCard({ st, t, cfg, tz, tf, pinned, onClose, style }:
  { st: OrderFlowState; t: number; cfg: OfConfig; tz: string; tf: string; pinned: boolean; onClose: () => void; style?: React.CSSProperties }) {
  const [, tick] = useState(0);
  useEffect(() => {                                   // live candle: follow footprint updates (<= 4/s)
    let v = st.fpV + st.profileV;
    const id = setInterval(() => { const n = st.fpV + st.profileV; if (n !== v) { v = n; tick((x) => x + 1); } }, 250);
    return () => clearInterval(id);
  }, [st]);
  const c = st.candles.find((x) => x.t === t);
  if (!c) return null;
  const col = cfg.ui.colors;
  const rows = cardRows(c);
  const buy = rows.reduce((a, r) => a + r.buy, 0), sell = rows.reduce((a, r) => a + r.sell, 0);
  const max = Math.max(1e-9, ...rows.map((r) => Math.max(r.buy, r.sell)));
  const heavy = buy > sell * 1.1 ? "buy" : sell > buy * 1.1 ? "sell" : null;
  const prof = st.profiles.get(t);
  const v = prof ? VERDICT[prof.verdict.label] ?? { label: prof.verdict.label.replace(/_/g, " ").toLowerCase(), tone: "flat" as const } : null;
  const oi = gainedOi(prof);
  const up = c.c >= c.o;
  const time = new Date(t).toLocaleTimeString("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit" });
  const hi = rows.length ? rows[0].price + (st.bucket ?? 0) : c.h, lo = rows.length ? rows[rows.length - 1].price : c.l;
  const span = Math.max(1e-9, Math.max(hi, c.h) - Math.min(lo, c.l));
  const top = Math.max(hi, c.h);
  const pct = (p: number) => `${((top - p) / span) * 100}%`;
  const fmtP = (p: number) => p.toLocaleString("en-IN", { maximumFractionDigits: 2 });
  const cell = (val: number, color: string, imb: boolean) => {
    const a = val >= MIN_TRADED ? 0.12 + 0.6 * (val / max) : 0;
    return (
      <div className="num flex h-[26px] items-center justify-center rounded-[5px] text-[13px] font-semibold"
        style={{ background: a ? `color-mix(in srgb, ${color} ${Math.round(a * 100)}%, transparent)` : "rgba(255,255,255,0.03)",
          boxShadow: imb ? `inset 0 0 0 1.5px ${col.imbalance_outline}` : undefined, color: val >= MIN_TRADED ? "var(--text)" : "transparent" }}>
        {val >= MIN_TRADED ? compact(val) : "·"}
      </div>
    );
  };
  return (
    <div className="of-card pointer-events-auto rounded-2xl border border-white/10 bg-[#0b1220]/95 p-3 text-ink shadow-2xl backdrop-blur"
      style={style} role="dialog" aria-label={`Candle ${time} footprint`}>
      <div className="mb-2 flex items-center gap-2">
        <span className="rounded-md bg-white/10 px-2 py-0.5 text-[11px] font-bold tracking-wider"><span className="uppercase">Candle</span> · {time} · {tf}</span>
        {c.backfilled && <span className="text-[11px] text-muted" title="Rebuilt from Nubra's 1-second history; buy / sell is estimated from the bid and ask">≈ history</span>}
        {v && (
          <span className={`ml-auto rounded-md px-2 py-0.5 text-[11px] font-bold uppercase tracking-wider ${
            v.tone === "up" ? "bg-up/20 text-up" : v.tone === "down" ? "bg-down/20 text-down" : v.tone === "warn" ? "bg-[#f59e0b]/20 text-[#fbbf24]" : "bg-white/10 text-muted"}`}>{v.label}</span>
        )}
        {pinned && <button className="ml-1 grid h-7 w-7 place-items-center rounded-md text-muted hover:bg-white/10" aria-label="Close" onClick={onClose}><X className="h-4 w-4" /></button>}
      </div>
      {!rows.length ? (
        <p className="py-6 text-center text-[13px] text-muted">{c.status === "no_orderflow" ? "No order-flow data for this candle." : "No trades in this candle."}</p>
      ) : (
        <div className="flex gap-3">
          <div className="min-w-0 flex-1">
            <div className="grid grid-cols-[64px_14px_1fr_1fr] gap-x-1.5 whitespace-nowrap pb-1 text-[10px] font-bold uppercase tracking-wide">
              <span /><span />
              <span className="text-center text-down">Bid·Sell</span>
              <span className="text-center text-up">Ask·Buy</span>
            </div>
            <div className="relative grid grid-cols-[64px_14px_1fr_1fr] gap-x-1.5 gap-y-1">
              <div className="pointer-events-none absolute bottom-0 left-[70px] top-0 w-[14px]" aria-hidden>
                <i className="absolute left-1/2 w-px -translate-x-1/2" style={{ top: pct(c.h), bottom: `calc(100% - ${pct(c.l)})`, background: up ? col.bullish : col.bearish }} />
                <i className="absolute left-[3px] right-[3px] rounded-sm" style={{ top: pct(Math.max(c.o, c.c)), height: `max(2px, ${(Math.abs(c.c - c.o) / span) * 100}%)`, background: up ? col.bullish : col.bearish }} />
              </div>
              {rows.map((r) => (
                <div key={r.price} className="contents">
                  <span className={`num self-center text-right text-[12px] ${r.poc && rows.length > 1 ? "font-bold text-ink" : "text-muted"}`}>
                    {fmtP(r.price)}{r.poc && rows.length > 1 ? " ◂" : ""}
                  </span>
                  <span />
                  <div className={heavy === "sell" ? "rounded-[6px] outline outline-1 outline-down/50" : ""}>{cell(r.sell, col.bearish, r.imb === "bear")}</div>
                  <div className={heavy === "buy" ? "rounded-[6px] outline outline-1 outline-up/50" : ""}>{cell(r.buy, col.bullish, r.imb === "bull")}</div>
                </div>
              ))}
            </div>
            {heavy && (
              <div className="mt-2 grid grid-cols-[64px_14px_1fr_1fr] gap-x-1.5 whitespace-nowrap text-center text-[10px] font-bold uppercase tracking-wide">
                <span /><span />
                <span>{heavy === "sell" && <span className="rounded bg-down px-1.5 py-0.5 text-white">Sell heavy</span>}</span>
                <span>{heavy === "buy" && <span className="rounded bg-up px-1.5 py-0.5 text-white">Buy heavy</span>}</span>
              </div>
            )}
          </div>
          <div className="w-[118px] shrink-0 self-start rounded-xl border border-white/10 bg-white/[0.04] p-2.5">
            <div className="text-[10px] font-bold uppercase tracking-wider text-muted">Is candle mein</div>
            <div className="mt-1.5 text-[10.5px] font-bold uppercase text-up">Buy</div>
            <div className="num text-[22px] font-bold leading-6 text-up">{compact(buy)}</div>
            <i className="mt-1 block h-1.5 rounded-full bg-up" style={{ width: `${(buy / Math.max(buy, sell, 1e-9)) * 100}%` }} />
            <div className="mt-2 text-[10.5px] font-bold uppercase text-down">Sell</div>
            <div className="num text-[22px] font-bold leading-6 text-down">{compact(sell)}</div>
            <i className="mt-1 block h-1.5 rounded-full bg-down" style={{ width: `${(sell / Math.max(buy, sell, 1e-9)) * 100}%` }} />
            <div className="mt-2 border-t border-white/10 pt-1.5 text-[11px] text-muted">
              Δ <b className={`num ${buy - sell >= 0 ? "text-up" : "text-down"}`}>{buy - sell >= 0 ? "+" : ""}{compact(buy - sell)}</b>
            </div>
            <div className="text-[10px] text-muted">{c.volume !== undefined ? `vol ${compact(c.volume)} · ` : ""}{cfg.imbalance_ratio}× imb.</div>
          </div>
        </div>
      )}
      {oi && (
        <div className="mt-3 border-t border-white/10 pt-2" data-testid="card-oi" title="Every change of open interest in this candle x the option's delta, added up over the chart's strikes and expiries">
          <div className="text-[10px] font-bold uppercase tracking-wider text-muted">Delta Wtd OI gained in this candle</div>
          <div className="mt-1 grid grid-cols-3 gap-2">
            {([["PE", oi.pe, "text-up"], ["CE", oi.ce, "text-down"], ["PE \u2212 CE", oi.net, oi.net > 0 ? "text-up" : oi.net < 0 ? "text-down" : "text-muted"]] as const).map(([name, v, tone]) => (
              <div key={name}><div className={`text-[10.5px] font-bold ${tone}`}>{name}</div><div className={`num whitespace-nowrap text-[16px] font-bold leading-5 ${tone}`}>{signed(v)}</div></div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
