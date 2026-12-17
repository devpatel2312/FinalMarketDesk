// Home > Historical: choose a day (calendar), an instrument and an expiry, then open the historical option chain.
import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { api, qs, useConfig } from "../lib/api";
import { monthGrid, shiftMonth } from "./calendar";

const WEEK = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const long = (d: string) => new Date(`${d}T00:00:00Z`).toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });

export function HistoryPicker({ onClose }: { onClose: () => void }) {
  const nav = useNavigate();
  const cfg = useConfig();
  const [symbol, setSymbol] = useState("NIFTY");
  const [picked, setPicked] = useState<string | null>(null);
  const [month, setMonth] = useState<string | null>(null);
  const [expiry, setExpiry] = useState<string | null>(null);
  const cal = useQuery({ queryKey: ["replay-calendar", symbol], retry: false, staleTime: 60_000,
    queryFn: () => api<{ first: string; last: string; days: string[] }>(`/api/replay/calendar?${qs({ symbol })}`) });
  const open = new Set(cal.data?.days ?? []);
  const date = picked && open.has(picked) ? picked : cal.data?.last ?? null;
  const exps = useQuery({ queryKey: ["replay-expiries", symbol, date], enabled: !!date, retry: false, staleTime: 600_000,
    queryFn: () => api<string[]>(`/api/replay/expiries?${qs({ symbol, date })}`) });
  const chosen = expiry && exps.data?.includes(expiry) ? expiry : exps.data?.[0] ?? null;      // nearest unless changed
  const shown = month ?? date?.slice(0, 7) ?? null;

  const box = useRef<HTMLFormElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    box.current?.focus();
    const on = (e: KeyboardEvent) => { if (e.key === "Escape") close.current(); };
    window.addEventListener("keydown", on);
    return () => { window.removeEventListener("keydown", on); before?.focus?.(); };
  }, []);

  const groups: [string, string[]][] = [["Indices", cfg.data?.indices ?? ["NIFTY"]], ["MCX", cfg.data?.commodities ?? []], ["Stocks", cfg.data?.stocks ?? []]];
  const error = (cal.error ?? exps.error) as Error | null;
  const navBtn = "raised grid h-9 w-9 place-items-center text-muted hover:text-ink disabled:opacity-30";
  return createPortal(
    <div className="fixed inset-0 z-50 grid place-items-center overflow-y-auto p-4" role="dialog" aria-modal="true" aria-labelledby="hist-title">
      <div className="fixed inset-0 bg-black/60" onClick={onClose} />
      <form ref={box} tabIndex={-1} className="panel relative w-full max-w-[400px] p-5 shadow-2xl outline-none"
        onSubmit={(e) => { e.preventDefault(); if (date && chosen) nav(`/history/chain?${qs({ s: symbol, d: date, e: chosen })}`); }}>
        <div className="mb-4 flex items-center justify-between">
          <h2 id="hist-title" className="text-[17px] font-semibold">Historical view</h2>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close"><X className="h-5 w-5" /></button>
        </div>

        <label className="mb-4 block text-[13px] text-muted">Instrument
          <select className="field mt-1 block w-full font-semibold" value={symbol} onChange={(e) => { setSymbol(e.target.value); setExpiry(null); }}>
            {groups.map(([g, l]) => l.length > 0 && <optgroup key={g} label={g}>{l.map((s) => <option key={s}>{s}</option>)}</optgroup>)}
          </select>
        </label>

        <div className="mb-1 text-[13px] text-muted">Date{date && <b className="ml-2 text-ink">{long(date)}</b>}</div>
        <div className="mb-4 rounded-xl border border-line p-3">
          <div className="mb-2 flex items-center justify-between">
            <button type="button" className={navBtn} aria-label="Previous month" disabled={!shown || shown <= (cal.data?.first ?? "").slice(0, 7)} onClick={() => setMonth(shiftMonth(shown!, -1))}><ChevronLeft className="h-4 w-4" /></button>
            <b className="text-[14px]" aria-live="polite">{shown ? new Date(`${shown}-01T00:00:00Z`).toLocaleDateString("en-IN", { month: "long", year: "numeric", timeZone: "UTC" }) : "…"}</b>
            <button type="button" className={navBtn} aria-label="Next month" disabled={!shown || shown >= (cal.data?.last ?? "").slice(0, 7)} onClick={() => setMonth(shiftMonth(shown!, 1))}><ChevronRight className="h-4 w-4" /></button>
          </div>
          <div className="grid grid-cols-7 gap-1 text-center">
            {WEEK.map((w) => <span key={w} className="text-[11px] text-muted">{w}</span>)}
            {(shown ? monthGrid(shown) : Array<null>(35).fill(null)).map((d, i) => d === null ? <span key={i} className="h-9" /> : (
              <button key={d} type="button" disabled={!open.has(d)} aria-pressed={d === date} aria-label={long(d)} onClick={() => { setPicked(d); setExpiry(null); }}
                className={`num h-9 rounded-lg text-[13.5px] ${d === date ? "bg-accent font-bold text-white" : open.has(d) ? "hover:bg-raised" : "text-muted opacity-35"}`}>{Number(d.slice(8))}</button>
            ))}
          </div>
        </div>

        <label className="mb-4 block text-[13px] text-muted">Expiry
          <select className="field mt-1 block w-full font-semibold" value={chosen ?? ""} disabled={!exps.data?.length} onChange={(e) => setExpiry(e.target.value)}>
            {!exps.data?.length && <option value="">{exps.isFetching || cal.isFetching ? "Loading expiries…" : "No expiries"}</option>}
            {exps.data?.map((e, i) => <option key={e} value={e}>{long(e)}{i === 0 ? " (nearest)" : ""}</option>)}
          </select>
        </label>
        {error && <p role="alert" className="mb-3 text-[13px] text-down">{error.message}</p>}
        <button type="submit" className="btn w-full justify-center" disabled={!date || !chosen}>Go</button>
      </form>
    </div>, document.body);
}
