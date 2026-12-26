// Signal analysis of an algo test run (pages/AlgoTest.tsx, Analysis tab): every trade, and every touch that was not traded
// followed as if it had been ("would", app/algos/expiry_lines.py), grouped and filtered in the browser. Nothing is asked again.
import { type AlgoNote, type AlgoTrade, eventsText, lineText, RESULT } from "./algo";
import type { AlgoDay } from "./algoRun";
import { describe } from "./srEvents";

export interface Entry {
  kind: "traded" | "skipped"; date: string; time: number; action: "BUY" | "SELL"; line: number; lineName: string;
  pair: string; support: string; resistance: string;
  /** index points: of the trade, or of the touch followed as if traded */
  points: number; won: boolean; best: number; worst: number;
  /** Rs, one lot; only trades that bought an option */
  money: number | null;
  /** how it ended: Target, Event turned ... ; for a skipped touch "Would reach target" / "Would end the day" */
  result: string;
  /** why a touch was not traded */
  reason: string | null;
}

const side = (s: "S" | "R", e: AlgoTrade["support"]) => { const d = describe({ side: s, ...e }); return `${d.name} (${d.signal})`; };

/** All entries of the finished parts of the run. Skipped touches count once they are followed to their end. */
export function entries(days: AlgoDay[]): Entry[] {
  const out: Entry[] = [];
  for (const d of days) {
    if (d.state === "error") continue;
    const common = (x: AlgoTrade | AlgoNote) => ({ date: d.date, action: x.action, line: x.line, lineName: lineText(x), pair: eventsText(x),
      support: side("S", x.support), resistance: side("R", x.resistance) });
    for (const t of d.trades ?? []) out.push({ ...common(t), kind: "traded", time: t.entry_time, points: t.points, won: t.points > 0, best: t.best, worst: t.worst,
      money: t.option ? t.option.money : null, result: RESULT[t.result], reason: null });
    for (const n of d.notes ?? []) if (n.would) out.push({ ...common(n), kind: "skipped", time: n.time, points: n.would_points ?? 0, won: (n.would_points ?? 0) > 0,
      best: n.best ?? 0, worst: n.worst ?? 0, money: null, result: n.would === "TARGET" ? "Would reach target" : "Would end the day", reason: n.reason });
  }
  return out.sort((a, b) => a.time - b.time);
}

const IST = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
/** Minutes after midnight in India. */
export function istMinutes(t: number): number {
  const [h, m] = IST.format(new Date(t)).split(":").map(Number);
  return h * 60 + m;
}
const hhmm = (m: number) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;

export const GROUPS = [
  { id: "pair", label: "Support + resistance event" }, { id: "support", label: "Support event" }, { id: "resistance", label: "Resistance event" },
  { id: "hour", label: "Time of day" }, { id: "line", label: "Line" }, { id: "weekday", label: "Weekday" }, { id: "result", label: "How it ended" },
  { id: "reason", label: "Why not traded" }] as const;
export type GroupBy = (typeof GROUPS)[number]["id"];
const DAY = new Intl.DateTimeFormat("en-IN", { weekday: "long", timeZone: "UTC" });

export function groupKey(e: Entry, by: GroupBy): string {
  switch (by) {
    case "pair": return e.pair;
    case "support": return e.support;
    case "resistance": return e.resistance;
    case "hour": { const h = Math.floor(istMinutes(e.time) / 60) * 60; return `${hhmm(h)}–${hhmm(h + 60)}`; }
    case "line": return e.lineName;
    case "weekday": return DAY.format(new Date(`${e.date}T00:00:00Z`));
    case "result": return e.result;
    case "reason": return e.reason ?? "Traded";
  }
}

export interface Filter { action: "all" | "BUY" | "SELL"; kind: "traded" | "skipped" | "both"; from: string; to: string }
export const ALL: Filter = { action: "all", kind: "traded", from: "09:15", to: "15:30" };
const minutesOf = (hm: string) => Number(hm.slice(0, 2)) * 60 + Number(hm.slice(3, 5));
export function filtered(list: Entry[], f: Filter): Entry[] {
  const a = minutesOf(f.from), b = minutesOf(f.to);
  return list.filter((e) => (f.action === "all" || e.action === f.action) && (f.kind === "both" || e.kind === f.kind) && istMinutes(e.time) >= a && istMinutes(e.time) < b);
}

export interface Group { key: string; action: "BUY" | "SELL" | "both"; entries: Entry[]; count: number; wins: number; winPct: number; points: number; average: number;
  best: number; worst: number; money: number | null; verdict: "good" | "bad" | "too few" }
export const ENOUGH_ENTRIES = 5;
/** Groups by `by`, buys and sells apart unless one of them is filtered out; the best points first. */
export function groups(list: Entry[], by: GroupBy, apart: boolean): Group[] {
  const map = new Map<string, Entry[]>();
  for (const e of list) {
    const k = `${apart ? `${e.action} ` : ""}${groupKey(e, by)}`;
    map.set(k, [...(map.get(k) ?? []), e]);
  }
  return [...map.entries()].map(([k, es]) => {
    const points = es.reduce((s, e) => s + e.points, 0), wins = es.filter((e) => e.won).length, paid = es.filter((e) => e.money !== null);
    return { key: apart ? k.slice(k.indexOf(" ") + 1) : k, action: apart ? es[0].action : "both" as const, entries: es, count: es.length, wins,
      winPct: Math.round((100 * wins) / es.length), points: Math.round(points * 100) / 100, average: Math.round((points / es.length) * 100) / 100,
      best: Math.round((es.reduce((s, e) => s + e.best, 0) / es.length) * 10) / 10, worst: Math.round((es.reduce((s, e) => s + e.worst, 0) / es.length) * 10) / 10,
      money: paid.length ? paid.reduce((s, e) => s + (e.money ?? 0), 0) : null,
      verdict: es.length < ENOUGH_ENTRIES ? "too few" as const : points > 0 ? "good" as const : "bad" as const };
  }).sort((a, b) => b.points - a.points);
}

/** For the rules: did the touches they stopped mostly win (the rule costs money) or lose (the rule saves money)? */
export function ruleVerdict(g: Group): string {
  if (g.count < ENOUGH_ENTRIES) return "too few touches";
  return g.points > 0 ? "stops winners – check this rule" : "stops losers – keep this rule";
}
