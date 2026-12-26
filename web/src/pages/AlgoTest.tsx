/** Algo testing: choose an algo, an instrument and one or more past days; the server runs it day by day (app/algo_test.py). */
import { useQuery } from "@tanstack/react-query";
import { Play, Square } from "lucide-react";
import { memo, useEffect, useRef, useState } from "react";
import { ErrorState, PageTitle, Segmented, Skeleton } from "../components/ui";
import { api, qs, useConfig } from "../lib/api";
import { indian } from "../lib/format";
import { DayCalendar } from "../replay/DayCalendar";
import { OrderList, percent, rupees } from "../components/AlgoOrders";
import { AgainstRules } from "../components/AgainstRules";
import { AlgoAnalysis } from "../components/AlgoAnalysis";
import { TradeLogics } from "../components/TradeLogics";
import { AlgoPlanForm, EventBoard, MoreRules, useAlgoSettings } from "../components/AlgoSettings";
import { type AlgoNote, type AlgoTrade, ENOUGH, eventsText, lineText, problem, RESULT, signalRows } from "../lib/algo";
import { type AlgoDay, type AlgoRun, type AlgoSummary, useAlgoRun } from "../lib/algoRun";
import { hms } from "../replay/replay";

interface Algo { id: string; name: string; about: string }
const REASON: Record<string, string> = { "OI DOWN": "no buy, OI is shifting to lower strikes", "OI UP": "no sell, OI is shifting to higher strikes",
  "OI CHANGE DOWN": "no buy, OI change is shifting to lower strikes", "OI CHANGE UP": "no sell, OI change is shifting to higher strikes",
  "RESISTANCE WTT RISING": "no sell, resistance is trying to move to the top (WTT % is increasing)", "SUPPORT WTB RISING": "no buy, support is trying to move to the bottom (WTB % is increasing)",
  "RESISTANCE WTB RISING": "no buy, resistance is trying to move to the bottom (WTB % is increasing)", "SUPPORT WTT RISING": "no sell, support is trying to move to the top (WTT % is increasing)",
  "DAY BULLISH": "no more sells today, support was bullish for too long", "DAY BEARISH": "no more buys today, resistance was bearish for too long",
  "NEVER TODAY": "over for today, a ticked event has appeared on the other side",
  "SUPPORT STILL BULLISH": "no sell, support is bullish and not friendly, stable or losing control",
  "RESISTANCE STILL BEARISH": "no buy, resistance is bearish and not friendly, stable or losing control",
  "ABOVE RESISTANCE": "no buy, the price was not below the resistance limit", "BELOW SUPPORT": "no sell, the price was not above the support limit",
  "SMALL TARGET": "the target was nearer than your smallest size", JUMPED: "the price jumped over the line and was already too far away", "BLOOD BATH": "no buy, one side has shifted from the top (2× Bearish, Blood Bath or 2× Blood Bath)", "BULL RUN": "no sell, one side has shifted from the bottom (2× Bullish, Bull Run or 2× Bull Run)", EVENTS: "the events did not allow this trade",
  "NO TARGET": "there is no next line, or the price had already passed it",
  "GAME PRESSURE DOWN": "no buy, game of percentage: a strike below support or resistance is rising, or the old support is still falling after a shift down",
  "GAME PRESSURE UP": "no sell, game of percentage: a strike above support or resistance is rising, or the old resistance is still falling after a shift up",
  "NO SUPPORT THERE": "no buy, no support line (strike, WTT / WTB, expected bottom or average) was near this line for the chosen minutes",
  "NO RESISTANCE THERE": "no sell, no resistance line (strike, WTT / WTB, expected top or average) was near this line for the chosen minutes",
  "SUPPORT JUST ARRIVED": "no buy, a support line has only just come down to this line", "RESISTANCE JUST ARRIVED": "no sell, a resistance line has only just come up to this line",
  "SUPPORT JUST SHIFTED DOWN": "no buy, support moved to a lower strike a few minutes ago", "RESISTANCE JUST SHIFTED UP": "no sell, resistance moved to a higher strike a few minutes ago",
  "NO DELTA BOX": "no trade, the last close's delta box is not known (TrueData Algo only; it needs the two sessions before)",
  "INSIDE DELTA BOX": "no trade, the price is inside the last close's delta box", "DELTA BOX BELOW": "no buy, the last close's delta box is below the price (sell side)",
  "DELTA BOX ABOVE": "no sell, the last close's delta box is above the price (buy side)",
  "WTB MOVE SMALLER": "no sell, a WTB strike came nearer to its level (a smaller move down); waiting for its % to rise",
  "WTT MOVE SMALLER": "no buy, a WTT strike came nearer to its level (a smaller move up); waiting for its % to rise",
  "LEVELS NOT STABLE": "support or resistance changed its strike within the chosen minutes", "NOT CONFIRMED": "after the waiting minutes the price was no longer near the line, or the trade was no longer allowed",
  "GAME NO BUY TODAY": "no buy for the rest of the day: support shifted down and then turned WTB below the new support",
  "GAME NO SELL TODAY": "no sell for the rest of the day: resistance shifted up and then turned WTT above the new resistance" } as const;
const dayName = (d: string) => new Date(`${d}T00:00:00Z`).toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short", timeZone: "UTC" });
const num = (v: number) => indian(v, 2);
const signed = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${indian(Math.abs(v), 2)}`;
const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "");

function Totals({ s, running }: { s: AlgoSummary; running: boolean }) {
  const cell = (label: string, value: string, sub: string, t = "") => (
    <div className="panel px-4 py-3"><div className="text-[12.5px] text-muted">{label}</div><div className={`num text-[22px] font-bold ${t}`}>{value}</div><div className="text-[12px] text-muted">{sub}</div></div>
  );
  return (
    <section aria-label="Total of all days" className="grid grid-cols-2 gap-3 lg:grid-cols-3">
      {cell("Total points", s.trades ? signed(s.points) : "—", s.average === null ? (running ? "testing…" : "no trades") : `${percent(s.pct)} of the price · ${signed(s.average)} per trade`, tone(s.points))}
      {cell("Options, 1 lot each", s.option ? rupees(s.option.money) : "—", s.option ? `${s.option.wins} won · ${s.option.losses} lost` : "no option bought", tone(s.option?.money ?? 0))}
      {cell("Average option return", s.option ? percent(s.option.average_pct) : "—", "per trade, of the option price paid", tone(s.option?.average_pct ?? 0))}
      {cell("Trades", String(s.trades), `${s.wins} won · ${s.losses} lost`)}
      {cell("Won", s.win_pct === null ? "—" : `${s.win_pct}%`, "of all trades")}
      {cell("How they ended", `${s.target} / ${s.stop} / ${s.event} / ${s.trail ?? 0} / ${s.smaller ?? 0} / ${s.day_end}`, "target / stop loss / event turned / trailing stop / move smaller / day end")}
    </section>
  );
}

/** Which pairs of events were good to trade, over all tested days. */
function Signals({ days }: { days: AlgoDay[] }) {
  const rows = signalRows(days.flatMap((d) => (d.state === "error" ? [] : d.trades ?? [])));
  return rows.length > 0 && (
    <details className="panel px-4 py-3 text-[13.5px]" data-testid="signals"><summary className="cursor-pointer font-semibold">Which signals were friendly? <span className="font-normal text-muted">{rows.filter((r) => r.verdict === "friendly").length} friendly · {rows.filter((r) => r.verdict === "not friendly").length} not friendly · {rows.filter((r) => r.verdict === "too few").length} with too few trades</span></summary>
      <div className="mt-2 overflow-x-auto"><table className="w-full min-w-[760px]">
        <thead className="text-left text-[12px] text-muted"><tr><th className="py-1.5 pr-3">Signal</th><th className="pr-3">Support / resistance event</th><th className="pr-3 text-right">Trades</th><th className="pr-3 text-right">Won</th><th className="pr-3 text-right">Points</th><th className="pr-3 text-right">Options</th><th>Verdict</th></tr></thead>
        <tbody>{rows.map((r) => (
          <tr key={r.key} className="border-t border-line">
            <td className={`py-1.5 pr-3 font-bold ${r.action === "SELL" ? "text-down" : "text-up"}`}>{r.action === "SELL" ? "Sell" : "Buy"}</td><td className="pr-3">{r.text}</td>
            <td className="num pr-3 text-right">{r.trades}</td><td className="num pr-3 text-right">{r.wins}</td>
            <td className={`num pr-3 text-right font-bold ${tone(r.points)}`}>{signed(r.points)}<span className="block text-[11.5px] font-normal">{percent(r.pct)}</span></td>
            <td className={`num pr-3 text-right ${tone(r.money ?? 0)}`}>{r.money === null ? "—" : rupees(r.money)}</td>
            <td className={r.verdict === "friendly" ? "font-semibold text-up" : r.verdict === "not friendly" ? "font-semibold text-down" : "text-muted"}>{r.verdict === "too few" ? "Too few trades" : r.verdict === "friendly" ? "Friendly" : "Not friendly"}</td>
          </tr>))}</tbody></table></div>
      <p className="mt-2 text-[12px] text-muted">Judged by points, from {ENOUGH} trades on. Test many days before you move an event to &ldquo;Not used&rdquo;.</p>
    </details>
  );
}

/** Over the touches of a day that were not traded: how many would have reached their target. Tells whether the rules stop good or bad trades. */
function WouldSummary({ notes }: { notes: AlgoNote[] }) {
  const done = notes.filter((n) => n.would), won = done.filter((n) => n.would === "TARGET" || (n.would_points ?? 0) > 0);
  if (!done.length) return null;
  const pts = done.reduce((a, n) => a + (n.would_points ?? 0), 0);
  return <p className="mt-2 text-[12.5px]">If all of these had been traded: {won.length} of {done.length} won, <b className={tone(pts)}>{signed(pts)} points</b>. {pts > 0 ? "The rules stopped more good trades than bad ones here." : "The rules kept you out of losing trades here."}</p>;
}

/** The running trades of all days, above everything else: profit or loss at the moment the test has reached. */
function OpenTrades({ days }: { days: AlgoDay[] }) {
  const open = days.filter((d) => d.open);
  return open.length > 0 && (
    <section aria-label="Open trades" className="grid gap-3 sm:grid-cols-2" data-testid="open-trades">
      {open.map((d) => { const t = d.open!; return (
        <div key={d.date} className="panel flex items-center gap-4 border-accent px-4 py-3">
          <div className="min-w-0 flex-1">
            <div className="text-[12.5px] text-muted">{dayName(d.date)} · open since <span className="num">{hms(t.entry_time)}</span></div>
            <div className="text-[15px] font-semibold"><span className={t.action === "SELL" ? "text-down" : "text-up"}>{t.action === "SELL" ? "Sell" : "Buy"}</span> <span className="num">{num(t.entry)}</span></div>
            <div className="text-[12.5px] text-muted">Target <span className="num">{t.target === null ? "—" : num(t.target)}</span> · Stop <span className="num">{t.stop === null ? "none" : num(t.stop)}</span>
              {(t.opt_target != null || t.opt_stop != null) && <> · option {t.opt_target != null && <>target <span className="num">{num(t.opt_target)}</span></>} {t.opt_stop != null && <>stop <span className="num">{num(t.opt_stop)}</span></>}</>}</div>
          </div>
          <div className="text-right"><div className={`num text-[24px] font-bold ${tone(t.points)}`}>{signed(t.points)} <span className="text-[14px]">{percent(t.pct)}</span></div>
            {t.option && <div className={`num text-[14px] font-semibold ${tone(t.option.pct)}`}>{t.option.strike} {t.option.type} {percent(t.option.pct)} · {rupees(t.option.money)}</div>}
            <div className="text-[12.5px] text-muted">at <span className="num">{num(t.exit)}</span>, <span className="num">{hms(t.exit_time)}</span></div></div>
        </div>); })}
    </section>
  );
}

/** A time that opens the order-flow chart at that moment, and "Chain" the option chain. The historical views of the same source:
 *  the TrueData page opens TrueData's, never Nubra's. */
const timeLink = (symbol: string, td: boolean) => (date: string, t: number) => {
  const at = (page: "orderflow" | "chain") => `${td ? "/truedata" : "/history"}/${page}?${qs({ s: symbol, d: date, t })}`;
  return <span className="whitespace-nowrap"><a className="num text-accent hover:underline" href={at("orderflow")} target="_blank" rel="noopener" title="Open the order-flow chart at this moment">{hms(t)}</a>
    <a className="ml-1 rounded border border-line px-1 text-[11px] font-semibold text-accent hover:bg-raised" href={at("chain")} target="_blank" rel="noopener" title="Open the option chain at this moment">Chain</a></span>;
};

const DayReport = memo(function DayReport({ d, symbol, td }: { d: AlgoDay; symbol: string; td: boolean }) {
  const link = timeLink(symbol, td), time = (t: number) => link(d.date, t);
  const rows: AlgoTrade[] = [...(d.trades ?? []), ...(d.open ? [d.open] : [])];
  const state = d.state === "done" ? null : d.state === "stopped" ? <span className="text-muted">Stopped{d.at ? <> at <span className="num">{hms(d.at)}</span></> : null}</span>
    : d.state === "live" ? <span className="font-semibold text-up" role="status">Live · <span className="num">{d.at ? hms(d.at) : ""}</span></span>
    : d.state === "error" ? <span role="alert" className="text-down">{d.error}</span>
    : <span className="text-muted">{d.state === "loading" ? `Loading history${d.progress?.[1] ? ` ${d.progress[0]}/${d.progress[1]}` : "…"}` : d.state === "testing" ? <>Testing… {d.at ? <span className="num">{hms(d.at)}</span> : null}{d.progress && d.progress[0] < d.progress[1] ? ` · loading ${d.progress[0]}/${d.progress[1]}` : ""}</> : "Waiting"}</span>;
  return (
    <section aria-label={dayName(d.date)} className="panel overflow-hidden">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 text-[14px]">
        <h2 className="text-[15px] font-semibold">{dayName(d.date)}</h2>
        {d.expiry && <span className="text-muted">Expiry {dayName(d.expiry)}</span>}
        {d.last_expiry && <span className="text-muted">Last expiry {dayName(d.last_expiry.expiry)} official close <span className="num">{num(d.last_expiry.close)}</span></span>}
        {state}
        {d.summary && (d.summary.trades > 0 || d.state === "done") && <span className={`num ml-auto font-bold ${tone(d.summary.points)}`}>{d.summary.trades ? `${signed(d.summary.points)} points (${percent(d.summary.pct)})${d.summary.option ? ` · options ${rupees(d.summary.option.money)}` : ""}` : "No trade"}</span>}
      </header>
      {d.trades && (d.state === "done" || rows.length > 0 || !!d.notes?.length || !!d.orders?.length) && <div className="border-t border-line px-4 py-3 text-[13.5px]">
        {rows.length > 0 && (
          <div className="-mx-4 overflow-x-auto px-4">
            <table className="w-full min-w-[1060px]">
              <thead className="text-left text-[12px] text-muted"><tr>
                <th className="py-1.5 pr-3">Signal</th><th className="pr-3">Line</th><th className="pr-3">Entry</th>
                <th className="pr-3 text-right">Target</th><th className="pr-3 text-right">Stop</th><th className="pr-3">Closed at</th><th className="pr-3">Result</th><th className="pr-3 text-right" title="Best and worst moment while the trade was open">Best / worst</th><th className="pr-3 text-right">Points</th><th className="text-right" title="Bought at the ask, sold at the bid, one lot">Option</th></tr></thead>
              <tbody>{rows.map((t) => (
                <tr key={t.entry_time} className={`border-t border-line ${t.result === "OPEN" ? "bg-accent/10" : ""}`}>
                  <td className={`py-2 pr-3 font-bold ${t.action === "SELL" ? "text-down" : "text-up"}`}>{t.action === "SELL" ? "Sell" : "Buy"}</td>
                  <td className="max-w-[300px] py-1.5 pr-3">{lineText(t)} <span className="num">{num(t.line)}</span><span className="block text-[11.5px] leading-snug text-muted">{eventsText(t)}</span></td>
                  <td className="pr-3">{time(t.entry_time)} <b className="num">{num(t.entry)}</b></td>
                  <td className="num pr-3 text-right">{t.target === null ? "—" : num(t.target)}{t.opt_target != null && <span className="block text-[11.5px] text-muted">option {num(t.opt_target)}</span>}</td>
                  <td className="num pr-3 text-right">{t.stop === null ? "—" : num(t.stop)}{t.opt_stop != null && <span className="block text-[11.5px] text-muted">option {num(t.opt_stop)}</span>}</td>
                  <td className="pr-3">{t.result === "OPEN" ? <span className="num text-muted">{hms(t.exit_time)}</span> : time(t.exit_time)} <b className="num">{num(t.exit)}</b></td>
                  <td className={`pr-3 ${t.result === "OPEN" ? "font-bold text-accent" : ""}`}>{RESULT[t.result]}</td>
                  <td className="num pr-3 text-right text-muted">{signed(t.best)} / {signed(t.worst)}</td>
                  <td className={`num pr-3 text-right font-bold ${tone(t.points)}`}>{signed(t.points)}<span className="block text-[11.5px] font-normal">{percent(t.pct)}</span></td>
                  <td className="num whitespace-nowrap text-right">{t.option ? <><b>{t.option.strike} {t.option.type}</b> <span className={`font-bold ${tone(t.option.pct)}`}>{percent(t.option.pct)}</span>
                    <span className="block text-[11.5px] text-muted">{num(t.option.paid)} → {num(t.option.sold)} · <span className={tone(t.option.money)}>{rupees(t.option.money)}</span></span></> : <span className="text-muted">none</span>}</td>
                </tr>))}</tbody>
            </table>
          </div>
        )}
        {!!d.orders?.length && <OrderList orders={d.orders} open={d.open?.option ?? null} time={time} />}
        {!!d.notes?.length && <details className="mt-2 text-muted"><summary className="cursor-pointer">{d.notes.length} touch{d.notes.length > 1 ? "es" : ""} without a trade</summary>
          {d.notes.map((n) => <p key={`${n.time}${n.line}${n.action}`} className="mt-1.5">{time(n.time)} <span className={`font-semibold ${n.action === "SELL" ? "text-down" : "text-up"}`}>{n.action === "SELL" ? "Sell" : "Buy"}</span> {lineText(n)} <span className="num">{num(n.line)}</span>: {REASON[n.reason]}. <span className="text-[12px]">{eventsText(n)}</span>
            {n.entry !== undefined && <span className="block text-[12.5px]">If traded at <span className="num">{num(n.entry)}</span>: {n.would === "TARGET" ? <b className="text-up">target reached, <span className="num">{signed(n.would_points ?? 0)}</span> points</b>
              : n.would === "DAY END" ? <b className={tone(n.would_points ?? 0)}>no target, <span className="num">{signed(n.would_points ?? 0)}</span> points at day end</b> : <span>still running</span>}
              {" "}· best <span className="num">{signed(n.best ?? 0)}</span> / worst <span className="num">{signed(n.worst ?? 0)}</span>{n.would_target == null && " · no target to follow"}</span>}</p>)}
          <WouldSummary notes={d.notes} /></details>}
        {d.state === "done" && !rows.length && !d.notes?.length && <p className="text-muted">Price did not touch a chosen line during the trading time.</p>}
        {d.minute_prices && <p className="mt-2 text-[12.5px] text-muted">TrueData has no ticks of this day: the price comes from its 1-minute bars (open, high, low, close).</p>}
        {!!d.ignored && <p className="mt-2 text-[12.5px] text-muted">{d.ignored} seconds of wrong index prices were left out: the index jumped while its options did not move.</p>}
        {d.complete === false && d.state === "done" && <p className="mt-2 text-[12.5px] text-muted">This session had only just ended when it was loaded.</p>}
      </div>}
    </section>
  );
});

interface TDInfo { configured: boolean; symbols: string[]; first: string; last: string; days: string[]; months: number }
interface TDCheck { name: string; ok: boolean; text: string }

/** The TrueData page: is a login there, and what can it get? */
function TrueDataBox({ info, symbol }: { info: TDInfo; symbol: string }) {
  const [checking, setChecking] = useState(false);
  const [got, setGot] = useState<TDCheck[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const check = async () => {
    setChecking(true); setErr(null);
    try { setGot(await api<TDCheck[]>(`/api/tdalgo/check?${qs({ symbol })}`)); } catch (e) { setErr(e instanceof Error ? e.message : "The check failed."); } finally { setChecking(false); }
  };
  return (
    <section aria-label="TrueData" className="panel space-y-2 px-4 py-3 text-[13.5px]" data-testid="truedata">
      <div className="flex flex-wrap items-center gap-3">
        <b>Data from TrueData only</b>
        <span className="text-muted">About {info.months} months of history. Nubra is never asked on this page.</span>
        <a className="text-accent hover:underline" href={`/truedata/chain?${qs({ s: symbol })}`} target="_blank" rel="noopener">Option chain (today, live)</a>
        <a className="text-accent hover:underline" href={`/truedata/orderflow?${qs({ s: symbol })}`} target="_blank" rel="noopener">Order flow (today, live)</a>
        {info.configured && <button type="button" className="btn-ghost ml-auto" disabled={checking} onClick={() => void check()}>{checking ? "Checking…" : "Check TrueData access"}</button>}
      </div>
      {!info.configured && <p role="alert" className="text-down">No TrueData login yet. Add <code>TRUEDATA_USER=</code> and <code>TRUEDATA_PASSWORD=</code> to the <code>.env</code> file, then restart the server.</p>}
      {err && <p role="alert" className="text-down">{err}</p>}
      {got && <ul className="space-y-0.5">{got.map((x) => <li key={x.name}><span className={x.ok ? "text-up" : "text-down"}>{x.ok ? "✓" : "✗"}</span> {x.name}: <span className="text-muted">{x.text}</span></li>)}</ul>}
    </section>
  );
}
/** Quick choices of many days at once. */
const SPANS = [{ label: "Last week", days: 5 }, { label: "Last month", days: 21 }, { label: "3 months", days: 63 }, { label: "6 months", days: 130 }];

export function TrueDataAlgoPage() { return <AlgoTestPage provider="truedata" />; }
export function SRStrategyPage() { return <AlgoTestPage algoId="sr_strategy" providerPicker />; }

export default function AlgoTestPage({ provider = "nubra", algoId, providerPicker = false }: { provider?: "nubra" | "truedata"; algoId?: string; providerPicker?: boolean }) {
  const [source, setSource] = useState<"nubra" | "truedata">(provider);
  const activeProvider = providerPicker ? source : provider;
  const td = activeProvider === "truedata", base = td ? "/api/tdalgo" : "/api/algo";
  const info = useQuery({ queryKey: ["tdalgo-info"], enabled: td, staleTime: 60_000, queryFn: () => api<TDInfo>("/api/tdalgo/info") });
  const cfg = useConfig();
  const algos = useQuery({ queryKey: ["algos"], queryFn: () => api<Algo[]>("/api/algo/list"), staleTime: Infinity });
  const [symbol, setSymbol] = useState("NIFTY");
  const [dates, setDates] = useState<string[]>([]);
  const [strategy, setStrategy] = useState({ rise: 10, from_time: "09:20", to_time: "15:15", target_points: 0, stop_points: 0, min_target_points: 0, wait_minutes: 0,
    use_game: true, exit_on_signal: true, exit_on_smaller_move: false, keep_next_day: false,
    book_target_once_per_line: false, trade_once_per_line: false });
  const alg = useAlgoSettings(symbol, (cfg.data?.commodities ?? []).includes(symbol));
  const [started, setStarted] = useState<AlgoRun | null>(null);
  const { run: r, error: lost } = useAlgoRun(started, base);
  const results = useRef<HTMLDivElement>(null);
  const shown = r?.id;
  useEffect(() => { if (shown) results.current?.scrollIntoView({ behavior: "smooth", block: "start" }); }, [shown]);      // below the long events board
  const [busy, setBusy] = useState(false);
  const [view, setView] = useState<"days" | "analysis">("days");
  const [err, setErr] = useState<string | null>(null);
  const nubraCal = useQuery({ queryKey: ["replay-calendar", symbol], retry: 1, staleTime: 60_000, enabled: !td,
    queryFn: () => api<{ first: string; last: string; days: string[] }>(`/api/replay/calendar?${qs({ symbol })}`) });
  const cal = td ? info : nubraCal;
  useEffect(() => { if (td && info.data && !info.data.symbols.includes(symbol)) setSymbol(info.data.symbols[0]); }, [td, info.data, symbol]);
  if (algos.isError) return <ErrorState error={algos.error} onRetry={() => algos.refetch()} />;
  if (!algos.data?.length || (td && !info.data)) return <Skeleton rows={6} />;
  const algo = algos.data.find((a) => a.id === algoId) ?? algos.data[0];
  const wrong = problem(alg.rules, alg.plan);
  const running = busy || r?.state === "running";
  const start = async () => {
    setBusy(true); setErr(null);
    try {
      const settings = algoId === "sr_strategy" ? strategy : alg.settings;
      const x = await api<AlgoRun>(`${base}/run`, { method: "POST", body: JSON.stringify({ algo: algo.id, symbol, dates, settings }) });
      setStarted(x);
    } catch (e) { setErr(e instanceof Error ? e.message : "Could not start the test."); } finally { setBusy(false); }
  };
  const groups: [string, string[]][] = td ? [["TrueData", info.data!.symbols]] : [["Indices", cfg.data?.indices ?? ["NIFTY"]], ["MCX", cfg.data?.commodities ?? []], ["Stocks", cfg.data?.stocks ?? []]];
  return (
    <div className="max-w-[1200px] space-y-4">
      <PageTitle>{algoId === "sr_strategy" ? "S/R Strategy" : td ? "TrueData algo testing" : "Algo testing"}</PageTitle>
      {providerPicker && <section className="panel flex flex-wrap items-center gap-3 px-4 py-3 text-[13.5px]">
        <b>Backtest data</b>
        <label className="text-muted">Provider <select className="field ml-2" value={source} onChange={(e) => { if (started?.state === "running") void api(`${base}/run/${started.id}/stop`, { method: "POST" }).catch(() => {}); setSource(e.target.value as "nubra" | "truedata"); setSymbol("NIFTY"); setDates([]); setStarted(null); }}>
          <option value="nubra">Nubra</option><option value="truedata">TrueData</option>
        </select></label>
        <span className="text-muted">The selected provider supplies historical prices and option chain data.</span>
      </section>}
      {td && <TrueDataBox info={info.data!} symbol={symbol} />}
      <section aria-label="Test" className="panel grid gap-5 p-4 md:grid-cols-[320px_1fr]">
        <div>
          <div className="mb-1 flex items-center text-[13px] text-muted">Dates <b className="ml-2 text-ink">{dates.length ? `${dates.length} selected` : "choose one or more"}</b>
            {dates.length > 0 && <button type="button" className="ml-auto text-accent hover:underline" onClick={() => setDates([])}>Clear</button>}</div>
          {td && cal.data && <div className="mb-2 flex flex-wrap gap-1.5">{SPANS.map((x) => <button key={x.label} type="button" className="btn-ghost !px-2.5 !py-1 text-[12.5px]"
            onClick={() => setDates(cal.data!.days.slice(-x.days))}>{x.label}</button>)}</div>}
          <DayCalendar cal={cal.data} selected={dates} onPick={(d) => setDates((x) => (x.includes(d) ? x.filter((y) => y !== d) : [...x, d].sort()))} />
          {cal.isError && <p role="alert" className="mt-1 text-[13px] text-down">{(cal.error as Error).message}</p>}
        </div>
        <div className="flex flex-col gap-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <label className="block text-[13px] text-muted">Instrument
              <select className="field mt-1 block w-full font-semibold" value={symbol} onChange={(e) => setSymbol(e.target.value)}>
                {groups.map(([g, l]) => l.length > 0 && <optgroup key={g} label={g}>{l.map((s) => <option key={s}>{s}</option>)}</optgroup>)}</select></label>
          </div>
          <p className="max-w-[65ch] text-[13.5px] text-muted">{algo.about} Each day uses its nearest expiry.</p>
          {algoId === "sr_strategy" ? <div className="grid gap-3 sm:grid-cols-3">
            <label className="text-[13px] text-muted">Previous S/R recovery (percentage points)
              <input className="field mt-1 block w-full" type="number" min={1} max={20} step={1} value={strategy.rise}
                onChange={(e) => setStrategy((x) => ({ ...x, rise: Number(e.target.value) }))} />
            </label>
            <label className="text-[13px] text-muted">Trade from
              <input className="field mt-1 block w-full" type="time" value={strategy.from_time}
                onChange={(e) => setStrategy((x) => ({ ...x, from_time: e.target.value }))} />
            </label>
            <label className="text-[13px] text-muted">Trade to
              <input className="field mt-1 block w-full" type="time" value={strategy.to_time}
                onChange={(e) => setStrategy((x) => ({ ...x, to_time: e.target.value }))} />
            </label>
            <label className="text-[13px] text-muted">Fixed target override (points, 0 = S/R note target)
              <input className="field mt-1 block w-full" type="number" min={0} step={1} value={strategy.target_points}
                onChange={(e) => setStrategy((x) => ({ ...x, target_points: Number(e.target.value) }))} />
            </label>
            <label className="text-[13px] text-muted">Stop loss (points, 0 = off)
              <input className="field mt-1 block w-full" type="number" min={0} step={1} value={strategy.stop_points}
                onChange={(e) => setStrategy((x) => ({ ...x, stop_points: Number(e.target.value) }))} />
            </label>
            <label className="text-[13px] text-muted">Wait before entry (minutes, 0 = none)
              <input className="field mt-1 block w-full" type="number" min={0} max={600} step={1} value={strategy.wait_minutes}
                onChange={(e) => setStrategy((x) => ({ ...x, wait_minutes: Number(e.target.value) }))} />
            </label>
            <label className="text-[13px] text-muted">Minimum target distance (points, 0 = off)
              <input className="field mt-1 block w-full" type="number" min={0} step={1} value={strategy.min_target_points}
                onChange={(e) => setStrategy((x) => ({ ...x, min_target_points: Number(e.target.value) }))} />
            </label>
            <label className="flex items-start gap-2 text-[13px] text-muted sm:col-span-3">
              <input className="mt-0.5" type="checkbox" checked={strategy.use_game}
                onChange={(e) => setStrategy((x) => ({ ...x, use_game: e.target.checked }))} />
              <span><b className="text-ink">Use game of percentage</b><span className="block">Uses rising-strike pressure and shift memory to filter or change S/R scenario signals.</span></span>
            </label>
            <label className="flex items-start gap-2 text-[13px] text-muted sm:col-span-3">
              <input className="mt-0.5" type="checkbox" checked={strategy.exit_on_smaller_move}
                onChange={(e) => setStrategy((x) => ({ ...x, exit_on_smaller_move: e.target.checked }))} />
              <span><b className="text-ink">Exit when WTT/WTB move gets smaller</b><span className="block">Off by default. When enabled, exits and pauses entries in that direction until the event resets.</span></span>
            </label>
            <label className="flex items-center gap-2 text-[13px] text-muted sm:col-span-3">
              <input type="checkbox" checked={strategy.exit_on_signal} onChange={(e) => setStrategy((x) => ({ ...x, exit_on_signal: e.target.checked }))} />
              Exit when the S/R signal changes direction or becomes neutral
            </label>
            <label className="flex items-start gap-2 text-[13px] text-muted sm:col-span-3">
              <input className="mt-0.5" type="checkbox" checked={strategy.keep_next_day}
                onChange={(e) => setStrategy((x) => ({ ...x, keep_next_day: e.target.checked }))} />
              <span><b className="text-ink">Keep an open trade into the next selected day</b><span className="block">Backtest days run in order; a position may stay open overnight until its target, stop, or exit signal.</span></span>
            </label>
            <label className="flex items-start gap-2 text-[13px] text-muted sm:col-span-3">
              <input className="mt-0.5" type="checkbox" checked={strategy.book_target_once_per_line}
                onChange={(e) => setStrategy((x) => ({ ...x, book_target_once_per_line: e.target.checked }))} />
              <span><b className="text-ink">Book target once per S/R line</b><span className="block">Only the first target hit for each support or resistance strike books that target.</span></span>
            </label>
            <label className="flex items-start gap-2 text-[13px] text-muted sm:col-span-3">
              <input className="mt-0.5" type="checkbox" checked={strategy.trade_once_per_line}
                onChange={(e) => setStrategy((x) => ({ ...x, trade_once_per_line: e.target.checked }))} />
              <span><b className="text-ink">Trade once per S/R line</b><span className="block">After the first entry on a support or resistance strike, skip later entries on that same line for the rest of that day.</span></span>
            </label>
          </div> : <p className="max-w-[65ch] text-[12.5px] text-muted">Simple flow: only your approved support/resistance event pairs can trade. A bullish touch buys a CE; a bearish touch buys a PE. Exit at the next line or the stop you set. This backtest sends no broker orders.</p>}
          {algoId !== "sr_strategy" && <AlgoPlanForm symbol={symbol} api={alg} />}
          <div className="mt-auto flex flex-wrap items-center gap-3">
            <button type="button" className="btn" disabled={!dates.length || running || (algoId !== "sr_strategy" && !!wrong)} onClick={() => void start()}><Play className="h-4 w-4" aria-hidden /> {running ? "Testing…" : "Start"}</button>
            {r?.state === "running" && <button type="button" className="btn-ghost" onClick={() => void api(`${base}/run/${r.id}/stop`, { method: "POST" }).catch((e) => setErr(e.message))}><Square className="h-4 w-4" aria-hidden /> Stop</button>}
            {algoId !== "sr_strategy" && wrong && <span role="alert" className="text-[13px] text-down">{wrong}</span>}
            {err && <span role="alert" className="text-[13px] text-down">{err}</span>}
          </div>
        </div>
      </section>
      {algoId !== "sr_strategy" && <details className="rounded-xl border border-line px-4 py-3">
        <summary className="cursor-pointer text-[14px] font-semibold">Advanced event rules and filters</summary>
        <p className="mb-3 mt-1 text-[12.5px] text-muted">Your current rules stay active while collapsed. Advanced filters can block an allowed trade, but cannot add an event pair or line outside the safety rules.</p>
        <div className="mt-3 space-y-4">
          <TradeLogics key={`l${symbol}`} api={alg} />
          <EventBoard key={`e${symbol}`} api={alg} />
          <AgainstRules key={`a${symbol}`} api={alg} />
          <MoreRules key={`m${symbol}`} api={alg} />
        </div>
      </details>}
      {lost && <p role="alert" className="text-[13px] text-down">{lost}</p>}
      {r && <div key={r.id} ref={results} className="min-h-screen scroll-mt-4 space-y-4">
        <p role="status" className="text-[13.5px] text-muted"><b className="text-ink">{r.symbol}</b> · {r.name} · {r.days.filter((d) => d.state === "done" || d.state === "error").length} of {r.days.length} days{r.state === "stopped" ? " · stopped" : ""}</p>
        <OpenTrades days={r.days} />
        <Totals s={r.total} running={r.state === "running"} />
        <Segmented label="Show" value={view} onChange={setView} options={[{ value: "days", label: "Day by day" }, { value: "analysis", label: "Analysis" }]} />
        {view === "days" ? <>
          <Signals days={r.days} />
          {r.days.map((d) => <DayReport key={d.date} d={d} symbol={r.symbol} td={td} />)}</>
          : <AlgoAnalysis days={r.days} reason={(x) => (REASON as Record<string, string>)[x] ?? x} time={timeLink(r.symbol, td)} />}
        <p className="text-[12.5px] text-muted">{algoId === "sr_strategy" ? "This strategy simulates entries and exits on the underlying price. It does not place broker orders." : <>All orders are simulated; nothing is sent to your broker. Points are points of the index or stock itself. {td ? "Options are bought and sold at the close of the last finished minute (TrueData's bars have no bid and ask), one lot each. OI and volume move once a minute." : "Options are bought at the ask and sold at the bid of that second, one lot each."} Brokerage and taxes are not included. Click a time to open the order-flow chart at that moment, or Chain for the option chain.</>}</p>
      </div>}
    </div>
  );
}
