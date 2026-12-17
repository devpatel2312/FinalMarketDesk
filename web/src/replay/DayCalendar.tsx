// Month calendar of past trading days. Days without a session cannot be picked; one or several can be selected.
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useState } from "react";
import { monthGrid, shiftMonth } from "./calendar";

const WEEK = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
export const longDay = (d: string) => new Date(`${d}T00:00:00Z`).toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });

export function DayCalendar({ cal, selected, onPick }:
  { cal: { first: string; last: string; days: string[] } | undefined; selected: string[]; onPick: (d: string) => void }) {
  const [month, setMonth] = useState<string | null>(null);
  const open = new Set(cal?.days ?? []);
  const shown = month ?? (selected[selected.length - 1] ?? cal?.last)?.slice(0, 7) ?? null;
  const nav = "raised grid h-9 w-9 place-items-center text-muted hover:text-ink disabled:opacity-30";
  return (
    <div className="rounded-xl border border-line p-3">
      <div className="mb-2 flex items-center justify-between">
        <button type="button" className={nav} aria-label="Previous month" disabled={!shown || shown <= (cal?.first ?? "").slice(0, 7)} onClick={() => setMonth(shiftMonth(shown!, -1))}><ChevronLeft className="h-4 w-4" /></button>
        <b className="text-[14px]" aria-live="polite">{shown ? new Date(`${shown}-01T00:00:00Z`).toLocaleDateString("en-IN", { month: "long", year: "numeric", timeZone: "UTC" }) : "…"}</b>
        <button type="button" className={nav} aria-label="Next month" disabled={!shown || shown >= (cal?.last ?? "").slice(0, 7)} onClick={() => setMonth(shiftMonth(shown!, 1))}><ChevronRight className="h-4 w-4" /></button>
      </div>
      <div className="grid grid-cols-7 gap-1 text-center">
        {WEEK.map((w) => <span key={w} className="text-[11px] text-muted">{w}</span>)}
        {(shown ? monthGrid(shown) : Array<null>(35).fill(null)).map((d, i) => d === null ? <span key={i} className="h-9" /> : (
          <button key={d} type="button" disabled={!open.has(d)} aria-pressed={selected.includes(d)} aria-label={longDay(d)} onClick={() => { setMonth(shown); onPick(d); }}
            className={`num h-9 rounded-lg text-[13.5px] ${selected.includes(d) ? "bg-accent font-bold text-white" : open.has(d) ? "hover:bg-raised" : "text-muted opacity-35"}`}>{Number(d.slice(8))}</button>
        ))}
      </div>
    </div>
  );
}
