/** Algo testing: choose an algo, an instrument and one or more past days; the server runs it day by day (app/algo_test.py). */
import { useQuery } from "@tanstack/react-query";
import { Play, Square } from "lucide-react";
import { Fragment, useState } from "react";
import { ErrorState, PageTitle, Skeleton } from "../components/ui";
import { api, qs, useConfig } from "../lib/api";
import { indian } from "../lib/format";
import { DayCalendar } from "../replay/DayCalendar";
import { hms } from "../replay/replay";

type Settings = Record<string, number | boolean>;
interface Algo { id: string; name: string; about: string; settings: Settings }
interface Trade {
  side: "TOP" | "BOTTOM"; action: "BUY" | "SELL"; touch_time: number; line: number; beyond: number; entry_time: number; entry: number; target: number;
  exit_time: number; exit: number; result: "TARGET" | "FAILED" | "DAY END"; points: number; best: number; worst: number;
}
interface Note { side: "TOP" | "BOTTOM"; time: number; line: number; beyond: number; outcome: "SOLID" | "NO RETURN" | "NO ROOM" }
interface Summary { trades: number; wins: number; losses: number; win_pct: number | null; points: number; average: number | null; target: number; failed: number; day_end: number }
interface Day {
  date: string; state: "waiting" | "loading" | "testing" | "done" | "error"; error?: string; progress?: [number, number]; expiry?: string; complete?: boolean;
  trades?: Trade[]; notes?: Note[]; summary?: Summary; between_pct?: number; nearest?: { top: number | null; bottom: number | null };
}
interface Run { id: string; symbol: string; name: string; state: "running" | "done" | "stopped"; settings: Settings; total: Summary; days: Day[] }

const LABEL: Record<string, { name: string; hint: string }> = {
  weakness_base: { name: "Taken off the weakness %", hint: "The 40 in your formula" },
  skip_minutes: { name: "Skip first minutes", hint: "Volume starts at zero, so the lines jump after the open" },
  exit_on_break: { name: "Exit if price breaks the high / low again", hint: "Off: hold until the target or the end of the day" },
};
const RESULT = { TARGET: "Target reached", FAILED: "Failed", "DAY END": "Day ended" } as const;
const OUTCOME = { SOLID: "Came back: solid signal", "NO RETURN": "Did not come back inside", "NO ROOM": "Came back, but the other line was already passed" } as const;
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
      {cell("How they ended", `${s.target} / ${s.failed} / ${s.day_end}`, "target / failed / day end")}
    </section>
  );
}

function DayReport({ d, symbol }: { d: Day; symbol: string }) {
  const at = (t: number) => `/history/orderflow?${qs({ s: symbol, d: d.date, t })}`;
  const time = (t: number) => <a className="num text-accent hover:underline" href={at(t)} target="_blank" rel="noopener" title="Open the chart at this moment">{hms(t)}</a>;
  const state = d.state === "done" ? null : d.state === "error" ? <span role="alert" className="text-down">{d.error}</span>
    : <span className="text-muted">{d.state === "loading" ? `Loading history${d.progress?.[1] ? ` ${d.progress[0]}/${d.progress[1]}` : "…"}` : d.state === "testing" ? "Testing…" : "Waiting"}</span>;
  const other = (d.notes ?? []).filter((n) => n.outcome !== "SOLID");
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
                <th className="py-1.5 pr-3">Signal</th><th className="pr-3">Touched line</th><th className="pr-3 text-right">Went past by</th><th className="pr-3">Solid at</th>
                <th className="pr-3 text-right">Target</th><th className="pr-3">Closed at</th><th className="pr-3">Result</th><th className="pr-3 text-right" title="Best and worst moment while the trade was open">Best / worst</th><th className="text-right">Points</th></tr></thead>
              <tbody>{d.trades.map((t) => (
                <tr key={t.entry_time} className="border-t border-line">
                  <td className={`py-2 pr-3 font-bold ${t.side === "TOP" ? "text-down" : "text-up"}`}>{t.side === "TOP" ? "Top · Sell" : "Bottom · Buy"}</td>
                  <td className="pr-3">{time(t.touch_time)} <span className="num">{num(t.line)}</span></td>
                  <td className="num pr-3 text-right">{num(t.beyond)}</td>
                  <td className="pr-3">{time(t.entry_time)} <b className="num">{num(t.entry)}</b></td>
                  <td className="num pr-3 text-right">{num(t.target)}</td>
                  <td className="pr-3">{time(t.exit_time)} <b className="num">{num(t.exit)}</b></td>
                  <td className="pr-3">{RESULT[t.result]}</td>
                  <td className="num pr-3 text-right text-muted">{signed(t.best)} / {signed(t.worst)}</td>
                  <td className={`num text-right font-bold ${tone(t.points)}`}>{signed(t.points)}</td>
                </tr>))}</tbody>
            </table>
          </div>
        )}
        {other.map((n) => <p key={n.time} className="mt-2 text-muted">Note: touched the expected {n.side.toLowerCase()} {num(n.line)} at {time(n.time)}, went past by <span className="num">{num(n.beyond)}</span>. {OUTCOME[n.outcome]}.</p>)}
        {!d.notes?.length && <p className="text-muted">Price never touched an expected line from the inside.
          {d.nearest?.top != null && <> Closest: <span className="num">{num(d.nearest.top)}</span> points below the top, <span className="num">{num(d.nearest.bottom ?? 0)}</span> above the bottom.</>}</p>}
        <p className="mt-2 text-[12.5px] text-muted">Price was between the two lines {d.between_pct}% of the day.{d.complete === false && " This session was still running."}</p>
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
  const [changed, setChanged] = useState<Settings>({});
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
  const settings = { ...algo.settings, ...changed };
  const r = run.data;
  const running = busy || r?.state === "running";
  const start = async () => {
    setBusy(true); setErr(null);
    try {
      const x = await api<Run>("/api/algo/run", { method: "POST", body: JSON.stringify({ algo: algo.id, symbol, dates, settings }) });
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
              <select className="field mt-1 block w-full font-semibold" value={algo.id} onChange={(e) => { setAlgoId(e.target.value); setChanged({}); }}>
                {algos.data.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select></label>
            <label className="block text-[13px] text-muted">Instrument
              <select className="field mt-1 block w-full font-semibold" value={symbol} onChange={(e) => setSymbol(e.target.value)}>
                {groups.map(([g, l]) => l.length > 0 && <optgroup key={g} label={g}>{l.map((s) => <option key={s}>{s}</option>)}</optgroup>)}</select></label>
          </div>
          <p className="max-w-[65ch] text-[13.5px] text-muted">{algo.about} Each day uses its nearest expiry.</p>
          <div className="flex flex-wrap gap-x-6 gap-y-3">
            {Object.entries(settings).map(([k, v]) => typeof v === "boolean" ? (
              <label key={k} className="flex items-center gap-2 text-[13.5px]" title={LABEL[k]?.hint}><input type="checkbox" checked={v} onChange={(e) => setChanged({ ...changed, [k]: e.target.checked })} /> {LABEL[k]?.name ?? k}</label>
            ) : (
              <label key={k} className="flex items-center gap-2 text-[13.5px]" title={LABEL[k]?.hint}>{LABEL[k]?.name ?? k}
                <input type="number" min={0} className="field num w-20" value={v} onChange={(e) => setChanged({ ...changed, [k]: Math.max(0, Number(e.target.value) || 0) })} /></label>
            ))}
          </div>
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
