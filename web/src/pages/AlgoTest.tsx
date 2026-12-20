/** Algo testing: choose an algo, an instrument and one or more past days; the server runs it day by day (app/algo_test.py). */
import { useQuery } from "@tanstack/react-query";
import { Play, Square } from "lucide-react";
import { memo, useEffect, useRef, useState } from "react";
import { ErrorState, PageTitle, Skeleton } from "../components/ui";
import { api, qs, useConfig } from "../lib/api";
import { indian } from "../lib/format";
import { DayCalendar } from "../replay/DayCalendar";
import { AlgoPlanForm, EventBoard, useAlgoSettings } from "../components/AlgoSettings";
import { type AlgoTrade, eventsText, problem, RESULT } from "../lib/algo";
import { type AlgoDay, type AlgoRun, type AlgoSummary, useAlgoRun } from "../lib/algoRun";
import { hms } from "../replay/replay";

interface Algo { id: string; name: string; about: string }
const REASON = { "OI DOWN": "no buy, OI is shifting to lower strikes", "OI UP": "no sell, OI is shifting to higher strikes",
  "OI CHANGE DOWN": "no buy, OI change is shifting to lower strikes", "OI CHANGE UP": "no sell, OI change is shifting to higher strikes",
  "RESISTANCE WTT RISING": "no sell, resistance is trying to move to the top (WTT % is increasing)", "SUPPORT WTB RISING": "no buy, support is trying to move to the bottom (WTB % is increasing)",
  "RESISTANCE WTB RISING": "no buy, resistance is trying to move to the bottom (WTB % is increasing)", "SUPPORT WTT RISING": "no sell, support is trying to move to the top (WTT % is increasing)",
  "ABOVE RESISTANCE": "no buy, the price was not below the resistance strike", "BELOW SUPPORT": "no sell, the price was not above the support strike",
  "SMALL TARGET": "the target was nearer than your smallest size", JUMPED: "the price jumped over the line and was already too far away", "BLOOD BATH": "no buy, one side has shifted from the top (2× Bearish, Blood Bath or 2× Blood Bath)", "BULL RUN": "no sell, one side has shifted from the bottom (2× Bullish, Bull Run or 2× Bull Run)", EVENTS: "the events were not in the right list",
  "NO TARGET": "there is no next line, or the price had already passed it" } as const;
const dayName = (d: string) => new Date(`${d}T00:00:00Z`).toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short", timeZone: "UTC" });
const num = (v: number) => indian(v, 2);
const signed = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${indian(Math.abs(v), 2)}`;
const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "");

function Totals({ s, running }: { s: AlgoSummary; running: boolean }) {
  const cell = (label: string, value: string, sub: string, t = "") => (
    <div className="panel px-4 py-3"><div className="text-[12.5px] text-muted">{label}</div><div className={`num text-[22px] font-bold ${t}`}>{value}</div><div className="text-[12px] text-muted">{sub}</div></div>
  );
  return (
    <section aria-label="Total of all days" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {cell("Total points", s.trades ? signed(s.points) : "—", s.average === null ? (running ? "testing…" : "no trades") : `${signed(s.average)} per trade`, tone(s.points))}
      {cell("Trades", String(s.trades), `${s.wins} won · ${s.losses} lost`)}
      {cell("Won", s.win_pct === null ? "—" : `${s.win_pct}%`, "of all trades")}
      {cell("How they ended", `${s.target} / ${s.stop} / ${s.event} / ${s.day_end}`, "target / stop loss / event turned / day end")}
    </section>
  );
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
            <div className="text-[12.5px] text-muted">Target <span className="num">{num(t.target)}</span> · Stop <span className="num">{t.stop === null ? "none" : num(t.stop)}</span></div>
          </div>
          <div className="text-right"><div className={`num text-[24px] font-bold ${tone(t.points)}`}>{signed(t.points)}</div>
            <div className="text-[12.5px] text-muted">at <span className="num">{num(t.exit)}</span>, <span className="num">{hms(t.exit_time)}</span></div></div>
        </div>); })}
    </section>
  );
}

const DayReport = memo(function DayReport({ d, symbol }: { d: AlgoDay; symbol: string }) {
  const at = (t: number) => `/history/orderflow?${qs({ s: symbol, d: d.date, t })}`;
  const time = (t: number) => <a className="num text-accent hover:underline" href={at(t)} target="_blank" rel="noopener" title="Open the chart at this moment">{hms(t)}</a>;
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
        {d.summary && (d.summary.trades > 0 || d.state === "done") && <span className={`num ml-auto font-bold ${tone(d.summary.points)}`}>{d.summary.trades ? `${signed(d.summary.points)} points` : "No trade"}</span>}
      </header>
      {d.trades && (d.state === "done" || rows.length > 0 || !!d.notes?.length) && <div className="border-t border-line px-4 py-3 text-[13.5px]">
        {rows.length > 0 && (
          <div className="-mx-4 overflow-x-auto px-4">
            <table className="w-full min-w-[860px]">
              <thead className="text-left text-[12px] text-muted"><tr>
                <th className="py-1.5 pr-3">Signal</th><th className="pr-3">Line</th><th className="pr-3">Entry</th>
                <th className="pr-3 text-right">Target</th><th className="pr-3 text-right">Stop</th><th className="pr-3">Closed at</th><th className="pr-3">Result</th><th className="pr-3 text-right" title="Best and worst moment while the trade was open">Best / worst</th><th className="text-right">Points</th></tr></thead>
              <tbody>{rows.map((t) => (
                <tr key={t.entry_time} className={`border-t border-line ${t.result === "OPEN" ? "bg-accent/10" : ""}`}>
                  <td className={`py-2 pr-3 font-bold ${t.action === "SELL" ? "text-down" : "text-up"}`}>{t.action === "SELL" ? "Sell" : "Buy"}</td>
                  <td className="max-w-[300px] py-1.5 pr-3">{t.action === "BUY" ? "Support" : "Resistance"} line <span className="num">{num(t.line)}</span><span className="block text-[11.5px] leading-snug text-muted">{eventsText(t)}</span></td>
                  <td className="pr-3">{time(t.entry_time)} <b className="num">{num(t.entry)}</b></td>
                  <td className="num pr-3 text-right">{num(t.target)}</td>
                  <td className="num pr-3 text-right">{t.stop === null ? "—" : num(t.stop)}</td>
                  <td className="pr-3">{t.result === "OPEN" ? <span className="num text-muted">{hms(t.exit_time)}</span> : time(t.exit_time)} <b className="num">{num(t.exit)}</b></td>
                  <td className={`pr-3 ${t.result === "OPEN" ? "font-bold text-accent" : ""}`}>{RESULT[t.result]}</td>
                  <td className="num pr-3 text-right text-muted">{signed(t.best)} / {signed(t.worst)}</td>
                  <td className={`num text-right font-bold ${tone(t.points)}`}>{signed(t.points)}</td>
                </tr>))}</tbody>
            </table>
          </div>
        )}
        {!!d.notes?.length && <details className="mt-2 text-muted"><summary className="cursor-pointer">{d.notes.length} touch{d.notes.length > 1 ? "es" : ""} without a trade</summary>
          {d.notes.map((n) => <p key={`${n.time}${n.line}${n.action}`} className="mt-1.5">{time(n.time)} {n.action === "BUY" ? "Support" : "Resistance"} line <span className="num">{num(n.line)}</span>: {REASON[n.reason]}. <span className="text-[12px]">{eventsText(n)}</span></p>)}</details>}
        {d.state === "done" && !rows.length && !d.notes?.length && <p className="text-muted">Price did not touch a last expiry line during the trading time.</p>}
        {!!d.ignored && <p className="mt-2 text-[12.5px] text-muted">{d.ignored} seconds of wrong index prices were left out: the index jumped while its options did not move.</p>}
        {d.complete === false && d.state === "done" && <p className="mt-2 text-[12.5px] text-muted">This session had only just ended when it was loaded.</p>}
      </div>}
    </section>
  );
});

export default function AlgoTestPage() {
  const cfg = useConfig();
  const algos = useQuery({ queryKey: ["algos"], queryFn: () => api<Algo[]>("/api/algo/list"), staleTime: Infinity });
  const [algoId, setAlgoId] = useState<string | null>(null);
  const [symbol, setSymbol] = useState("NIFTY");
  const [dates, setDates] = useState<string[]>([]);
  const alg = useAlgoSettings(symbol, (cfg.data?.commodities ?? []).includes(symbol));
  const [started, setStarted] = useState<AlgoRun | null>(null);
  const { run: r, error: lost } = useAlgoRun(started);
  const results = useRef<HTMLDivElement>(null);
  const shown = r?.id;
  useEffect(() => { if (shown) results.current?.scrollIntoView({ behavior: "smooth", block: "start" }); }, [shown]);      // below the long events board
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const cal = useQuery({ queryKey: ["replay-calendar", symbol], retry: 1, staleTime: 60_000,
    queryFn: () => api<{ first: string; last: string; days: string[] }>(`/api/replay/calendar?${qs({ symbol })}`) });
  if (algos.isError) return <ErrorState error={algos.error} onRetry={() => algos.refetch()} />;
  if (!algos.data) return <Skeleton rows={6} />;
  const algo = algos.data.find((a) => a.id === algoId) ?? algos.data[0];
  const wrong = problem(alg.rules, alg.plan);
  const running = busy || r?.state === "running";
  const start = async () => {
    setBusy(true); setErr(null);
    try {
      const x = await api<AlgoRun>("/api/algo/run", { method: "POST", body: JSON.stringify({ algo: algo.id, symbol, dates, settings: alg.settings }) });
      setStarted(x);
    } catch (e) { setErr(e instanceof Error ? e.message : "Could not start the test."); } finally { setBusy(false); }
  };
  const groups: [string, string[]][] = [["Indices", cfg.data?.indices ?? ["NIFTY"]], ["MCX", cfg.data?.commodities ?? []], ["Stocks", cfg.data?.stocks ?? []]];
  return (
    <div className="max-w-[1200px] space-y-4">
      <PageTitle>Algo testing</PageTitle>
      <section aria-label="Test" className="panel grid gap-5 p-4 md:grid-cols-[320px_1fr]">
        <div>
          <div className="mb-1 flex items-center text-[13px] text-muted">Dates <b className="ml-2 text-ink">{dates.length ? `${dates.length} selected` : "choose one or more"}</b>
            {dates.length > 0 && <button type="button" className="ml-auto text-accent hover:underline" onClick={() => setDates([])}>Clear</button>}</div>
          <DayCalendar cal={cal.data} selected={dates} onPick={(d) => setDates((x) => (x.includes(d) ? x.filter((y) => y !== d) : [...x, d].sort()))} />
          {cal.isError && <p role="alert" className="mt-1 text-[13px] text-down">{(cal.error as Error).message}</p>}
        </div>
        <div className="flex flex-col gap-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <label className="block text-[13px] text-muted">Algo name
              <select className="field mt-1 block w-full font-semibold" value={algo.id} onChange={(e) => setAlgoId(e.target.value)}>
                {algos.data.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select></label>
            <label className="block text-[13px] text-muted">Instrument
              <select className="field mt-1 block w-full font-semibold" value={symbol} onChange={(e) => setSymbol(e.target.value)}>
                {groups.map(([g, l]) => l.length > 0 && <optgroup key={g} label={g}>{l.map((s) => <option key={s}>{s}</option>)}</optgroup>)}</select></label>
          </div>
          <p className="max-w-[65ch] text-[13.5px] text-muted">{algo.about} Each day uses its nearest expiry.</p>
          <AlgoPlanForm symbol={symbol} api={alg} />
          <div className="mt-auto flex flex-wrap items-center gap-3">
            <button type="button" className="btn" disabled={!dates.length || running || !!wrong} onClick={() => void start()}><Play className="h-4 w-4" aria-hidden /> {running ? "Testing…" : "Start"}</button>
            {r?.state === "running" && <button type="button" className="btn-ghost" onClick={() => void api(`/api/algo/run/${r.id}/stop`, { method: "POST" }).catch((e) => setErr(e.message))}><Square className="h-4 w-4" aria-hidden /> Stop</button>}
            {wrong && <span role="alert" className="text-[13px] text-down">{wrong}</span>}
            {err && <span role="alert" className="text-[13px] text-down">{err}</span>}
          </div>
        </div>
      </section>
      <EventBoard api={alg} />
      {lost && <p role="alert" className="text-[13px] text-down">{lost}</p>}
      {r && <div key={r.id} ref={results} className="min-h-screen scroll-mt-4 space-y-4">
        <p role="status" className="text-[13.5px] text-muted"><b className="text-ink">{r.symbol}</b> · {r.name} · {r.days.filter((d) => d.state === "done" || d.state === "error").length} of {r.days.length} days{r.state === "stopped" ? " · stopped" : ""}</p>
        <OpenTrades days={r.days} />
        <Totals s={r.total} running={r.state === "running"} />
        {r.days.map((d) => <DayReport key={d.date} d={d} symbol={r.symbol} />)}
        <p className="text-[12.5px] text-muted">Points are points of the index or stock itself, not option profit. Brokerage and slippage are not included. Click a time to see that moment on the chart.</p>
      </div>}
    </div>
  );
}
