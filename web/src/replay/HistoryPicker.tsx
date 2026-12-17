// Home > Historical: choose a day (calendar), an instrument and an expiry, then open the historical option chain.
import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { api, qs, useConfig } from "../lib/api";
import { DayCalendar, longDay as long } from "./DayCalendar";


export function HistoryPicker({ onClose }: { onClose: () => void }) {
  const nav = useNavigate();
  const cfg = useConfig();
  const [symbol, setSymbol] = useState("NIFTY");
  const [picked, setPicked] = useState<string | null>(null);
  const [expiry, setExpiry] = useState<string | null>(null);
  const cal = useQuery({ queryKey: ["replay-calendar", symbol], retry: false, staleTime: 60_000,
    queryFn: () => api<{ first: string; last: string; days: string[] }>(`/api/replay/calendar?${qs({ symbol })}`) });
  const open = new Set(cal.data?.days ?? []);
  const date = picked && open.has(picked) ? picked : cal.data?.last ?? null;
  const exps = useQuery({ queryKey: ["replay-expiries", symbol, date], enabled: !!date, retry: false, staleTime: 600_000,
    queryFn: () => api<string[]>(`/api/replay/expiries?${qs({ symbol, date })}`) });
  const chosen = expiry && exps.data?.includes(expiry) ? expiry : exps.data?.[0] ?? null;      // nearest unless changed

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
        <div className="mb-4"><DayCalendar cal={cal.data} selected={date ? [date] : []} onPick={(d) => { setPicked(d); setExpiry(null); }} /></div>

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
