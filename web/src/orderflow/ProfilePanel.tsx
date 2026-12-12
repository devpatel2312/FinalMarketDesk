// Candle PROFILE panel (docs/SPEC.md "CANDLE PROFILE"; Prompt 10). Shows the hovered / clicked candle or
// the live one. Live values update in place at most 5x per second (sampled from OrderFlowState, never per
// WebSocket message); a value that changed since the previous update flashes green (up) or red (down).
import { X } from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { compact, type OrderFlowState } from "./state";
import type { CandleProfile, ProfileNow, ProfileSection } from "./types";

const TIME = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
const SESSION_IN = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });   // session day key (as the backend)
const SESSION_UTC = new Intl.DateTimeFormat("en-CA", { timeZone: "UTC" });
export const PROFILE_UPDATE_MS = 200;                                                  // <= 5 updates per second
const VERDICT_TONE: Record<string, string> = {
  "BUYERS PUSH": "bg-up/20 text-up", "SELLERS PUSH": "bg-down/20 text-down",
  ABSORPTION: "bg-[#f59e0b]/20 text-[#b45309] dark:text-[#fbbf24]", BALANCED: "bg-raised text-muted",
};
type Tab = "CE" | "PE" | "TOTAL";

const px = (v: number | null | undefined) => (v === null || v === undefined ? "—" : v.toLocaleString("en-IN", { maximumFractionDigits: 2 }));
const q = (v: number | null | undefined) => (v === null || v === undefined ? "—" : Math.abs(v) >= 1000 ? compact(v) : v.toFixed(Math.abs(v) < 10 ? 2 : 1));
const sg = (v: number) => `${v > 0 ? "+" : ""}${q(v)}`;

/** Profile to show: `picked` (hovered or clicked candle) or the live (newest) one. Sampled every 200 ms. */
export function useProfile(st: OrderFlowState, picked: number | null): { profile: CandleProfile | null; now: ProfileNow | null } {
  const [s, set] = useState<{ profile: CandleProfile | null; now: ProfileNow | null }>({ profile: null, now: null });
  useEffect(() => {
    let v = -1;
    const pick = () => {
      if (st.profileV === v) return;
      v = st.profileV;
      let cur: CandleProfile | null = picked !== null ? st.profiles.get(picked) ?? null : null;
      if (picked === null) for (const x of st.profiles.values()) if (!cur || x.t > cur.t) cur = x;
      if (cur && cur.cum_delta === undefined) {          // live candles arrive without it: session sum
        const fmt = cur.trade_count_approx ? SESSION_IN : SESSION_UTC;
        const day = fmt.format(new Date(cur.t));
        let cum = 0;
        for (const x of st.profiles.values()) if (x.t <= cur.t && fmt.format(new Date(x.t)) === day) cum += x.delta;
        cur = { ...cur, cum_delta: cum };
      }
      set({ profile: cur, now: st.profileNow });
    };
    pick();
    const id = setInterval(pick, PROFILE_UPDATE_MS);
    return () => clearInterval(id);
  }, [st, picked]);
  return s;
}

/** Remembers each value per candle+field and flashes it when it changes (a re-keyed span restarts the animation). */
function useFlash() {
  const prev = useRef(new Map<string, number>());
  return (key: string, v: number | null | undefined, text: ReactNode): ReactNode => {
    const p = prev.current.get(key);
    const val = v ?? 0;
    prev.current.set(key, val);
    const dir = p === undefined || p === val ? "" : val > p ? "of-flash-up" : "of-flash-down";
    return <span key={dir ? `${key}:${val}` : key} className={`rounded px-0.5 ${dir}`}>{text}</span>;
  };
}

const Badge = ({ children, title }: { children: ReactNode; title?: string }) =>
  <span title={title} className="ml-1 rounded bg-[#f59e0b]/20 px-1 text-[9.5px] font-semibold uppercase text-[#b45309] dark:text-[#fbbf24]">{children}</span>;

function Group({ title, children, badge }: { title: string; children: ReactNode; badge?: ReactNode }) {
  return (
    <section className="border-t border-line/70 py-1.5">
      <h4 className="mb-1 text-[12px] font-bold uppercase tracking-wide text-muted">{title}{badge}</h4>
      <div className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">{children}</div>
    </section>
  );
}
const Line = ({ k, children }: { k: string; children: ReactNode }) =>
  <><span className="font-sans text-muted">{k}</span><span className="num text-right">{children}</span></>;

function BigBars({ buy, sell, buyLabel, sellLabel }: { buy: number; sell: number; buyLabel: string; sellLabel: string }) {
  const tot = buy + sell;
  const pct = tot > 0 ? (buy / tot) * 100 : 50;
  return (
    <div className="mb-2">
      <div className="mb-1 flex justify-between text-[12px] font-semibold"><span className="text-up">{buyLabel}</span><span className="text-down">{sellLabel}</span></div>
      <div className="flex h-7 overflow-hidden rounded-md bg-raised">
        <div className="num flex items-center bg-up/80 pl-2 text-[13px] font-bold text-white" style={{ width: `${pct}%` }}>{buy > 0 ? q(buy) : ""}</div>
        <div className="num flex flex-1 items-center justify-end bg-down/80 pr-2 text-[13px] font-bold text-white">{sell > 0 ? q(sell) : ""}</div>
      </div>
      <div className="num mt-0.5 flex justify-between text-[12px] font-semibold text-muted"><span>{tot > 0 ? `${pct.toFixed(0)}%` : "—"}</span><span>× |Δ|</span><span>{tot > 0 ? `${(100 - pct).toFixed(0)}%` : "—"}</span></div>
    </div>
  );
}

function MoneyBars({ bull, bear }: { bull: number; bear: number }) {
  const m = Math.max(Math.abs(bull), Math.abs(bear)) || 1;
  const bar = (v: number, tone: string) => (
    <div className="flex h-3 items-center"><div className={`h-full rounded-sm ${tone} ${v < 0 ? "opacity-50" : ""}`} style={{ width: `${(Math.abs(v) / m) * 100}%` }} /></div>
  );
  return (
    <div className="col-span-2 mb-1 grid grid-cols-[48px_1fr] items-center gap-x-2 gap-y-1 text-[11px]">
      <span className="text-up">Bull ₹</span>{bar(bull, "bg-up")}
      <span className="text-down">Bear ₹</span>{bar(bear, "bg-down")}
    </div>
  );
}

export function ProfilePanel({ profile, now, picked, hovering, onClose, unit }:
  { profile: CandleProfile | null; now: ProfileNow | null; picked: number | null; hovering: boolean; onClose: () => void; unit: string }) {
  const [tab, setTab] = useState<Tab>("TOTAL");
  const flash = useFlash();
  const live = picked === null;
  const t = profile?.t ?? 0;
  const f = (field: string, v: number | null | undefined, text: ReactNode) => (live ? flash(`${t}:${tab}:${field}`, v, text) : text);
  const S: ProfileSection | null = profile ? profile[tab] : null;
  const N = now ? now[tab] : null;
  const u = unit === "lots" ? "lots" : "units";
  const buy = !S ? 0 : tab === "TOTAL" ? S.aggression.bull_dq : S.ask.dq;
  const sell = !S ? 0 : tab === "TOTAL" ? S.aggression.bear_dq : S.bid.dq;
  return (
    <aside className="panel flex max-h-[60dvh] w-full shrink-0 flex-col overflow-y-auto p-3 md:max-h-none md:w-[400px] text-[13.5px] leading-6" aria-label="Candle profile">
      <div className="mb-1 flex items-center justify-between">
        <b className="text-[13.5px]">
          {profile ? `Is candle mein BUY / SELL · ${profile.tf} · ${TIME.format(new Date(profile.t))}` : "Candle profile"}
          {live && profile ? <span className="ml-1 text-[11px] text-up" title="following the newest candle">● latest</span> : hovering ? <span className="ml-1 text-[11px] text-muted">(hover)</span> : null}
        </b>
        <button onClick={onClose} aria-label="Close profile" className="text-muted hover:text-ink"><X className="h-4 w-4" /></button>
      </div>
      <BigBars buy={buy} sell={sell} buyLabel={tab === "TOTAL" ? "BUY (bullish)" : `${tab} ASK traded`} sellLabel={tab === "TOTAL" ? "SELL (bearish)" : `${tab} BID traded`} />
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className={`rounded-full px-2.5 py-0.5 text-[12.5px] font-bold ${VERDICT_TONE[profile?.verdict.label ?? "BALANCED"] ?? ""}`}>
          {profile?.verdict.label ?? "NO TRADES YET"}
        </span>
        {profile?.verdict.label === "ABSORPTION" &&
          <span className="text-muted">{profile.verdict.aggressor === "bull" ? "buying" : "selling"} absorbed at <b className="num text-ink">{px(profile.verdict.absorbed_at)}</b></span>}
        {profile && <span className="num text-muted">move {sg(profile.verdict.move ?? 0)}</span>}
      </div>
      <div role="tablist" aria-label="Section" className="raised mb-1 inline-flex self-start p-0.5">
        {(["CE", "PE", "TOTAL"] as Tab[]).map((x) => (
          <button key={x} role="tab" aria-selected={tab === x} onClick={() => setTab(x)}
            className={`rounded-[8px] px-3 py-1 text-[12px] font-semibold ${tab === x ? "bg-accent text-white" : "text-muted"}`}>{x}</button>
        ))}
      </div>

      {!S ? (
        <p className="py-2 text-muted">No executions in this candle yet: the tick-comparison numbers stay at zero until ticks move.</p>
      ) : (<>
        <Group title="Price">
          <Line k="O / H / L / C">{px(profile!.price.o)} / {px(profile!.price.h)} / {px(profile!.price.l)} / {px(profile!.price.c)}</Line>
          <Line k="VWAP (at trades)">{px(profile!.price.vwap)}</Line>
          {Object.entries(profile!.price.forwards).map(([e, F]) => <Line key={e} k={`Forward ${e.slice(5)}`}>{px(F)}</Line>)}
        </Group>
        <Group title={`Volume (${u})`} badge={profile!.trade_count_approx ? <Badge title="Nubra has no per-trade count: each volume increase counts as one trade">approx</Badge> : undefined}>
          <Line k="Traded">{f("vol", S.volume.lots, q(S.volume.lots))}</Line>
          <Line k="× |Δ|">{f("voldq", S.volume.dq, q(S.volume.dq))}</Line>
          <Line k="Trades">{f("trades", S.volume.trades, S.volume.trades)}</Line>
        </Group>
        <Group title="Ask traded (buy aggressor)">
          <Line k={u}>{f("ask", S.ask.lots, q(S.ask.lots))}</Line>
          <Line k="× |Δ|">{f("askdq", S.ask.dq, q(S.ask.dq))}</Line>
          <Line k="Orders consumed">{f("asko", S.ask.orders, q(S.ask.orders))}</Line>
          <Line k="Trades">{S.ask.trades}</Line>
        </Group>
        <Group title="Bid traded (sell aggressor)">
          <Line k={u}>{f("bid", S.bid.lots, q(S.bid.lots))}</Line>
          <Line k="× |Δ|">{f("biddq", S.bid.dq, q(S.bid.dq))}</Line>
          <Line k="Orders consumed">{f("bido", S.bid.orders, q(S.bid.orders))}</Line>
          <Line k="Trades">{S.bid.trades}</Line>
        </Group>
        <Group title="Inside spread">
          <Line k={u}>{f("in", S.inside.lots, q(S.inside.lots))}</Line>
          <Line k="× |Δ|">{q(S.inside.dq)}</Line>
          <Line k="Resolved by">near {q(S.inside.resolved.near)} · tick {q(S.inside.resolved.tick)} · index {q(S.inside.resolved.index)} · split {q(S.inside.resolved.split)}</Line>
          <Line k="Confirmation">{S.confirmation.pct === null ? "—" : `${S.confirmation.pct.toFixed(0)}% of ${S.confirmation.total}`}</Line>
        </Group>
        <Group title="Book change (open → close)">
          <Line k="Bid lots / orders">{S.book.open && S.book.close ? `${q(S.book.open[0])} → ${q(S.book.close[0])} / ${q(S.book.open[1])} → ${q(S.book.close[1])}` : "—"}</Line>
          <Line k="Ask lots / orders">{S.book.open && S.book.close ? `${q(S.book.open[2])} → ${q(S.book.close[2])} / ${q(S.book.open[3])} → ${q(S.book.close[3])}` : "—"}</Line>
          <Line k="Change bid | ask">{S.book.change ? <>{f("bkb", S.book.change[0], sg(S.book.change[0]))} | {f("bka", S.book.change[2], sg(S.book.change[2]))}</> : "—"}</Line>
          <Line k="Cancelled ask | bid">{f("cxa", S.cancelled.ask_lots, q(S.cancelled.ask_lots))} | {f("cxb", S.cancelled.bid_lots, q(S.cancelled.bid_lots))}</Line>
        </Group>
        <Group title="OI & build-up">
          <Line k="Start → end">{q(S.oi.start)} → {f("oiend", S.oi.end, q(S.oi.end))}</Line>
          <Line k="Change (× |Δ|)">{f("oich", S.oi.change_lots, sg(S.oi.change_lots))} ({q(S.oi.change_dq)})</Line>
          <Line k="Open / close / transfer">{q(S.oi.opening)} / {q(S.oi.closing)} / {q(S.oi.transfer)}</Line>
          <Line k="Unallocated">{q(S.oi.unallocated)}{S.oi.unallocated > 0 ? <Badge title="traded lots waiting for the option's next OI update">pending OI</Badge> : null}</Line>
          <Line k="Build-up"><b>{S.oi.buildup ?? "—"}</b></Line>
        </Group>
        <Group title="Money flow (Δ-weighted)" badge={S.money.margin_estimated_lots > 0 ? <Badge title="writer margin = margin_pct × index × lot (config) until Nubra's margin API is enabled">estimated</Badge> : undefined}>
          <MoneyBars bull={S.money.bull} bear={S.money.bear} />
          <Line k="Bull ₹ / Bear ₹">{f("mbull", S.money.bull, q(S.money.bull))} / {f("mbear", S.money.bear, q(S.money.bear))}</Line>
          <Line k="Net · bull share">{f("mnet", S.money.net, sg(S.money.net))} · {S.money.bull_share_pct === null ? "—" : `${S.money.bull_share_pct.toFixed(0)}%`}</Line>
          <Line k="Capital added / released">{q(S.money.added)} / {q(S.money.released)}</Line>
          <Line k="Passive bull / bear">{q(S.money.passive_bull)} / {q(S.money.passive_bear)}</Line>
          <Line k="Bull P&L / Bear P&L">{f("pnl", S.pnl.bull, sg(S.pnl.bull))} / {sg(S.pnl.bear)}</Line>
        </Group>
        <Group title="Delta">
          <Line k="Candle delta">{f("delta", profile!.delta, <b className={profile!.delta >= 0 ? "text-up" : "text-down"}>{sg(profile!.delta)}</b>)}</Line>
          <Line k="Cumulative">{profile!.cum_delta === undefined ? "—" : sg(profile!.cum_delta)}</Line>
          <Line k="POC">{px(profile!.poc)}</Line>
        </Group>
        <Group title="Top strikes">
          {([["Bull", profile!.top_bull, "text-up"], ["Bear", profile!.top_bear, "text-down"]] as const).map(([k, rows, tone]) => (
            <Line key={k} k={`${k} flow`}>{rows.length ? rows.map((r) => (
              <div key={`${r.expiry}${r.strike}${r.type}`}>{r.expiry.slice(5)} {r.strike} {r.type} <span className={tone}>{q(r.flow)}</span></div>
            )) : "—"}</Line>
          ))}
        </Group>
      </>)}

      {N && (live || !S) && (
        <Group title="Resting book & OI now">
          <Line k="Bid lots / orders">{f("nbl", N.bid_lots, q(N.bid_lots))} / {q(N.bid_orders)}</Line>
          <Line k="Ask lots / orders">{f("nal", N.ask_lots, q(N.ask_lots))} / {q(N.ask_orders)}</Line>
          <Line k="Open interest (lots)">{f("noi", N.oi_lots, q(N.oi_lots))}</Line>
        </Group>
      )}
    </aside>
  );
}
