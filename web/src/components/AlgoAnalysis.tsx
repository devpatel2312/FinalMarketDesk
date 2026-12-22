/** Analysis tab of an algo test (pages/AlgoTest.tsx): which signals, times and lines earned, and which rules stopped winners. */
import { ChevronDown, ChevronRight } from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";
import { ALL, entries, type Filter, filtered, type Group, type GroupBy, GROUPS, groups, ruleVerdict } from "../lib/analysis";
import type { AlgoDay } from "../lib/algoRun";
import { indian } from "../lib/format";
import { rupees } from "./AlgoOrders";
import { Segmented } from "./ui";

const signed = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${indian(Math.abs(v), 2)}`;
const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "");
const dayName = (d: string) => new Date(`${d}T00:00:00Z`).toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short", timeZone: "UTC" });

function Table({ rows, by, reason, time, rules }: { rows: Group[]; by: GroupBy; reason: (r: string) => string; time: (date: string, t: number) => ReactNode; rules?: boolean }) {
  const [open, setOpen] = useState<string | null>(null);
  const name = (g: Group) => (by === "reason" && g.key !== "Traded" ? reason(g.key) : g.key);
  if (!rows.length) return <p className="py-3 text-[13px] text-muted">Nothing matches these filters.</p>;
  return (
    <div className="-mx-4 overflow-x-auto px-4"><table className="w-full min-w-[860px] text-[13px]">
      <thead className="text-left text-[12px] text-muted"><tr><th className="py-1.5 pr-3">Group</th><th className="pr-3 text-right">Count</th><th className="pr-3 text-right">Won</th>
        <th className="pr-3 text-right">Points</th><th className="pr-3 text-right">Per entry</th><th className="pr-3 text-right" title="Average best and worst points while it ran">Avg best / worst</th>
        <th className="pr-3 text-right">Options</th><th>{rules ? "What the rule does" : "Verdict"}</th></tr></thead>
      <tbody>{rows.map((g) => { const id = `${g.action}${g.key}`, on = open === id; return [
        <tr key={id} className="cursor-pointer border-t border-line hover:bg-raised" onClick={() => setOpen(on ? null : id)}>
          <td className="py-1.5 pr-3">{on ? <ChevronDown className="mr-1 inline h-3.5 w-3.5" aria-hidden /> : <ChevronRight className="mr-1 inline h-3.5 w-3.5" aria-hidden />}
            {g.action !== "both" && <b className={g.action === "SELL" ? "text-down" : "text-up"}>{g.action === "SELL" ? "Sell" : "Buy"} </b>}{name(g)}</td>
          <td className="num pr-3 text-right">{g.count}</td><td className="num pr-3 text-right">{g.winPct}%</td>
          <td className={`num pr-3 text-right font-bold ${tone(g.points)}`}>{signed(g.points)}</td><td className={`num pr-3 text-right ${tone(g.average)}`}>{signed(g.average)}</td>
          <td className="num pr-3 text-right text-muted">{signed(g.best)} / {signed(g.worst)}</td>
          <td className={`num pr-3 text-right ${tone(g.money ?? 0)}`}>{g.money === null ? "—" : rupees(g.money)}</td>
          <td className={g.verdict === "too few" ? "text-muted" : (rules ? g.points <= 0 : g.points > 0) ? "font-semibold text-up" : "font-semibold text-down"}>
            {rules ? ruleVerdict(g) : g.verdict === "too few" ? "Too few" : g.verdict === "good" ? "Earned" : "Lost"}</td>
        </tr>,
        on && <tr key={`${id}-list`} className="bg-raised/50"><td colSpan={8} className="px-3 py-2">
          <ul className="space-y-1">{g.entries.map((e) => (
            <li key={`${e.kind}${e.time}${e.line}`} className="flex flex-wrap gap-x-3 text-[12.5px]">
              <span className="w-[90px] text-muted">{dayName(e.date)}</span>{time(e.date, e.time)}
              <b className={e.action === "SELL" ? "text-down" : "text-up"}>{e.action === "SELL" ? "Sell" : "Buy"}</b><span>{e.lineName} <span className="num">{indian(e.line, 2)}</span></span>
              <span className={`num font-semibold ${tone(e.points)}`}>{signed(e.points)}</span><span className="text-muted">{e.result}{e.reason ? ` · ${reason(e.reason)}` : ""}</span>
              {e.money !== null && <span className={`num ${tone(e.money)}`}>{rupees(e.money)}</span>}</li>))}</ul></td></tr>]; })}</tbody>
    </table></div>
  );
}

export function AlgoAnalysis({ days, reason, time }: { days: AlgoDay[]; reason: (r: string) => string; time: (date: string, t: number) => ReactNode }) {
  const all = useMemo(() => entries(days), [days]);
  const [f, setF] = useState<Filter>(ALL);
  const [by, setBy] = useState<GroupBy>("pair");
  const list = useMemo(() => filtered(all, f), [all, f]);
  const rows = useMemo(() => groups(list, by, f.action === "all"), [list, by, f.action]);
  const skipped = useMemo(() => groups(filtered(all, { ...f, kind: "skipped" }), "reason", false), [all, f]);
  const total = list.reduce((s, e) => s + e.points, 0);
  const clock = (k: "from" | "to", label: string) => <label className="text-[13px] text-muted">{label}
    <input type="time" className="field num ml-2 w-28" aria-label={label} value={f[k]} onChange={(e) => e.target.value && setF({ ...f, [k]: e.target.value })} /></label>;
  if (!all.length) return <p className="panel px-4 py-3 text-[13.5px] text-muted">No finished trades or touches yet.</p>;
  return (
    <div className="space-y-4" data-testid="analysis">
      <section aria-label="Filters" className="panel flex flex-wrap items-center gap-x-5 gap-y-3 px-4 py-3">
        <Segmented label="Direction" value={f.action} onChange={(action) => setF({ ...f, action })} options={[{ value: "all", label: "Buys and sells" }, { value: "BUY", label: "Buys" }, { value: "SELL", label: "Sells" }]} />
        <Segmented label="Which entries" value={f.kind} onChange={(kind) => setF({ ...f, kind })} options={[{ value: "traded", label: "Trades" }, { value: "skipped", label: "Not traded (if they had been)" }, { value: "both", label: "Both" }]} />
        {clock("from", "From")}{clock("to", "To")}
        <label className="text-[13px] text-muted">Group by
          <select className="field ml-2" value={by} onChange={(e) => setBy(e.target.value as GroupBy)}>{GROUPS.map((g) => <option key={g.id} value={g.id}>{g.label}</option>)}</select></label>
        {(f !== ALL || by !== "pair") && <button type="button" className="ml-auto text-[13px] text-accent hover:underline" onClick={() => { setF(ALL); setBy("pair"); }}>Reset</button>}
      </section>
      <section aria-label="Groups" className="panel px-4 py-3">
        <h2 className="text-[15px] font-semibold">{GROUPS.find((g) => g.id === by)!.label} <span className="text-[13px] font-normal text-muted">· {list.length} entries · <span className={tone(total)}>{signed(total)} points</span></span></h2>
        <p className="mb-2 text-[12px] text-muted">Click a row to see its entries; click a time to open the chart. Judge a group only from {5} entries on, and test many days.</p>
        <Table rows={rows} by={by} reason={reason} time={time} />
      </section>
      <section aria-label="Rules" className="panel px-4 py-3">
        <h2 className="text-[15px] font-semibold">What the rules stopped</h2>
        <p className="mb-2 text-[12px] text-muted">Touches that were not traded, followed as if they had been (index points, same target, no stop). A rule whose stopped touches would have earned costs you trades.</p>
        <Table rows={skipped} by="reason" reason={reason} time={time} rules />
      </section>
    </div>
  );
}
