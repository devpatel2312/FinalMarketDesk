/** Algo testing: choose an algo, an instrument and one or more past days; the server runs it day by day (app/algo_test.py). */
import { useQuery } from "@tanstack/react-query";
import { Play, Square } from "lucide-react";
import { Fragment, useState } from "react";
import { ErrorState, PageTitle, Skeleton } from "../components/ui";
import { api, qs, useConfig } from "../lib/api";
import { indian } from "../lib/format";
import { DayCalendar } from "../replay/DayCalendar";
import { AlgoSettings, algoSettings } from "../components/AlgoSettings";
import { usePrefs } from "../lib/store";
import { type AlgoNote, type AlgoTrade, eventsText, lineName, RESULT } from "../orderflow/signals";
import { hms } from "../replay/replay";

interface Algo { id: string; name: string; about: string }
interface Summary { trades: number; wins: number; losses: number; win_pct: number | null; points: number; average: number | null; target: number; stop: number; event: number; day_end: number }
interface Day {
  date: string; state: "waiting" | "loading" | "testing" | "done" | "error"; error?: string; progress?: [number, number]; expiry?: string; complete?: boolean;
  trades?: AlgoTrade[]; notes?: AlgoNote[]; summary?: Summary;
}
interface Run { id: string; symbol: string; name: string; state: "running" | "done" | "stopped"; total: Summary; days: Day[] }

const REASON = { EVENTS: "the events did not agree", "NO SPACE": "no space to the target line" } as const;
const dayName = (d: string) => new Date(`${d}T00:00:00Z`).toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short", timeZone: "UTC" });
const num = (v: number) => indian(v, 2);
const signed = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${indian(Math.abs(v), 2)}`;
const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "");

function Totals({ s, running }: { s: Summary; running: boolean }) {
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

function DayReport({ d, symbol }: { d: Day; symbol: string }) {
  const at = (t: number) => `/history/orderflow?${qs({ s: symbol, d: d.date, t })}`;
  const time = (t: number) => <a className="num text-accent hover:underline" href={at(t)} target="_blank" rel="noopener" title="Open the chart at this moment">{hms(t)}</a>;
  const state = d.state === "done" ? null : d.state === "error" ? <span role="alert" className="text-down">{d.error}</span>
    : <span className="text-muted">{d.state === "loading" ? `Loading history${d.progress?.[1] ? ` ${d.progress[0]}/${d.progress[1]}` : "…"}` : d.state === "testing" ? "Testing…" : "Waiting"}</span>;
  return (
    <section aria-label={dayName(d.date)} className="panel overflow-hidden">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 text-[14px]">
        <h2 className="text-[15px] font-semibold">{dayName(d.date)}</h2>
        {d.expiry && <span className="text-muted">Expiry {dayName(d.expiry)}</span>}
        {state}
        {d.summary && <span className={`num ml-auto font-bold ${tone(d.summary.points)}`}>{d.summary.trades ? `${signed(d.summary.points)} points` : "No trade"}</span>}
      </header>
      {d.state === "done" && <div className="border-t border-line px-4 py-3 text-[13.5px]">
        {!!d.trades?.length && (
          <div className="-mx-4 overflow-x-auto px-4">
            <table className="w-full min-w-[860px]">
              <thead className="text-left text-[12px] text-muted"><tr>
                <th className="py-1.5 pr-3">Signal</th><th className="pr-3">Line</th><th className="pr-3">Entry</th>
                <th className="pr-3 text-right">Target</th><th className="pr-3 text-right">Stop</th><th className="pr-3">Closed at</th><th className="pr-3">Result</th><th className="pr-3 text-right" title="Best and worst moment while the trade was open">Best / worst</th><th className="text-right">Points</th></tr></thead>
              <tbody>{d.trades.map((t) => (
                <tr key={t.entry_time} className="border-t border-line">
                  <td className={`py-2 pr-3 font-bold ${t.action === "SELL" ? "text-down" : "text-up"}`}>{t.action === "SELL" ? "Sell" : "Buy"}</td>
                  <td className="max-w-[300px] py-1.5 pr-3">{lineName(t)} <span className="num">{num(t.line)}</span><span className="block text-[11.5px] leading-snug text-muted">{eventsText(t)}</span></td>
                  <td className="pr-3">{time(t.entry_time)} <b className="num">{num(t.entry)}</b></td>
                  <td className="num pr-3 text-right">{num(t.target)}</td>
                  <td className="num pr-3 text-right">{t.stop === null ? "—" : num(t.stop)}</td>
                  <td className="pr-3">{time(t.exit_time)} <b className="num">{num(t.exit)}</b></td>
                  <td className="pr-3">{RESULT[t.result]}</td>
                  <td className="num pr-3 text-right text-muted">{signed(t.best)} / {signed(t.worst)}</td>
                  <td className={`num text-right font-bold ${tone(t.points)}`}>{signed(t.points)}</td>
                </tr>))}</tbody>
            </table>
          </div>
        )}
        {!!d.notes?.length && <details className="mt-2 text-muted"><summary className="cursor-pointer">{d.notes.length} touch{d.notes.length > 1 ? "es" : ""} without a trade</summary>
          {d.notes.map((n) => <p key={`${n.time}${n.kind}${n.action}`} className="mt-1.5">{time(n.time)} {lineName(n)} <span className="num">{num(n.line)}</span>: {REASON[n.reason]}. <span className="text-[12px]">{eventsText(n)}</span></p>)}</details>}
        {!d.trades?.length && !d.notes?.length && <p className="text-muted">Price did not touch any chosen line.</p>}
        {d.complete === false && <p className="mt-2 text-[12.5px] text-muted">This session was still running.</p>}
      </div>}
    </section>
  );
}

export default function AlgoTestPage() {
  const cfg = useConfig();
  const algos = useQuery({ queryKey: ["algos"], queryFn: () => api<Algo[]>("/api/algo/list"), staleTime: Infinity });
  const [algoId, setAlgoId] = useState<string | null>(null);
  const [symbol, setSymbol] = useState("NIFTY");
  const [dates, setDates] = useState<string[]>([]);
  const prefs = usePrefs();
  const [runId, setRunId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const cal = useQuery({ queryKey: ["replay-calendar", symbol], retry: 1, staleTime: 60_000,
    queryFn: () => api<{ first: string; last: string; days: string[] }>(`/api/replay/calendar?${qs({ symbol })}`) });
  const run = useQuery({ queryKey: ["algo-run", runId], enabled: !!runId, retry: 1, queryFn: () => api<Run>(`/api/algo/run/${runId}`),
    refetchInterval: (q) => (q.state.data?.state === "running" || !q.state.data ? 1_000 : false) });
  if (algos.isError) return <ErrorState error={algos.error} onRetry={() => algos.refetch()} />;
  if (!algos.data) return <Skeleton rows={6} />;
  const algo = algos.data.find((a) => a.id === algoId) ?? algos.data[0];
  const r = run.data;
  const running = busy || r?.state === "running";
  const start = async () => {
    setBusy(true); setErr(null);
    try {
      const x = await api<Run>("/api/algo/run", { method: "POST", body: JSON.stringify({ algo: algo.id, symbol, dates, settings: algoSettings(prefs, symbol) }) });
      setRunId(x.id);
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
          <AlgoSettings symbol={symbol} />
          <p className="text-[12.5px] text-muted">These settings are also used for the signals on the order-flow chart.</p>
          <div className="mt-auto flex flex-wrap items-center gap-3">
            <button type="button" className="btn" disabled={!dates.length || running} onClick={() => void start()}><Play className="h-4 w-4" aria-hidden /> {running ? "Testing…" : "Start"}</button>
            {r?.state === "running" && <button type="button" className="btn-ghost" onClick={() => void api(`/api/algo/run/${r.id}/stop`, { method: "POST" }).then(() => run.refetch())}><Square className="h-4 w-4" aria-hidden /> Stop</button>}
            {err && <span role="alert" className="text-[13px] text-down">{err}</span>}
          </div>
        </div>
      </section>
      {run.isError && <p role="alert" className="text-[13px] text-down">{(run.error as Error).message}</p>}
      {r && <Fragment key={r.id}>
        <p role="status" className="text-[13.5px] text-muted"><b className="text-ink">{r.symbol}</b> · {r.name} · {r.days.filter((d) => d.state === "done" || d.state === "error").length} of {r.days.length} days{r.state === "stopped" ? " · stopped" : ""}</p>
        <Totals s={r.total} running={r.state === "running"} />
        {r.days.map((d) => <DayReport key={d.date} d={d} symbol={r.symbol} />)}
        <p className="text-[12.5px] text-muted">Points are points of the index or stock itself, not option profit. Brokerage and slippage are not included. Click a time to see that moment on the chart.</p>
      </Fragment>}
    </div>
  );
}
