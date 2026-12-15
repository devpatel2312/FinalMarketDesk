// Settings: which instruments are loaded, by the clock (IST). Automatic = every NSE / BSE index until the switch
// time, every MCX commodity after it. Custom = the user's own list for each half of the day.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Moon, Search, Sun } from "lucide-react";
import { useState } from "react";
import { api } from "../lib/api";
import { Segmented } from "./ui";

type Mode = "auto" | "custom";
export interface SessionOptions {
  indices: string[]; stocks: string[]; commodities: string[]; nse_selected: string[]; mcx_selected: string[];
  mode: Mode; switch_at: string; active_session: "NSE" | "MCX" | "OFF"; session_symbols: string[]; loaded: string[]; group: string;
}

/** Session schedule and the symbols of the active group; refreshed so the 16:00 switch shows up by itself. */
export const useSession = () => useQuery({ queryKey: ["startup-symbols"], queryFn: () => api<SessionOptions>("/api/startup-symbols"),
  refetchInterval: (q) => (q.state.data && q.state.data.active_session !== "OFF" ? 20_000 : 3_000) });

const clock = (hhmm: string) => {
  const [h, m] = hhmm.split(":").map(Number);
  return `${h % 12 || 12}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
};

function Chip({ label, on, onClick }: { label: string; on: boolean; onClick?: () => void }) {
  const look = on ? "border-accent bg-accent/15 text-ink" : "border-line text-muted";
  if (!onClick) return <span className={`rounded-full border px-3 py-1 text-[12.5px] font-semibold ${look}`}>{label}</span>;
  return (
    <button type="button" aria-pressed={on} onClick={onClick}
      className={`inline-flex items-center gap-1 rounded-full border px-3 py-1 text-[12.5px] font-semibold transition-colors hover:text-ink ${look}`}>
      {on && <Check className="h-3.5 w-3.5 text-accent" aria-hidden />}{label}
    </button>
  );
}

function Group({ icon, title, time, active, children }:
  { icon: React.ReactNode; title: string; time: string; active: boolean; children: React.ReactNode }) {
  return (
    <div className={`min-w-0 rounded-xl border p-4 ${active ? "border-accent" : "border-line"}`}>
      <div className="mb-3 flex items-center gap-2">
        <span className="text-muted" aria-hidden>{icon}</span>
        <div className="min-w-0"><div className="text-[14px] font-semibold">{title}</div><div className="text-[12px] text-muted">{time}</div></div>
        {active && <span className="ml-auto shrink-0 rounded-full bg-up/15 px-2 py-0.5 text-[11px] font-semibold text-up">Active now</span>}
      </div>
      <div className="flex flex-wrap gap-2">{children}</div>
    </div>
  );
}

export function SessionSchedule() {
  const qc = useQueryClient();
  const q = useSession();
  const [draft, setDraft] = useState<{ nse: string[]; mcx: string[] } | null>(null);      // custom lists being edited
  const [find, setFind] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const d = q.data;
  if (q.isError && !d) return <p className="py-4 text-[13px] text-down">Could not load the session schedule.</p>;
  if (!d) return <p className="py-4 text-[13px] text-muted">Loading instruments…</p>;

  const mode: Mode = draft ? "custom" : d.mode;
  const saved = { nse: d.nse_selected, mcx: d.mcx_selected };
  const lists = mode === "auto" ? { nse: d.indices, mcx: d.commodities } : draft ?? saved;
  const toggle = (g: "nse" | "mcx", s: string) => {
    setMsg(null);
    setDraft({ ...lists, [g]: lists[g].includes(s) ? lists[g].filter((x) => x !== s) : [...lists[g], s] });
  };
  const save = async (next: Mode, l: { nse: string[]; mcx: string[] }) => {
    setBusy(true); setMsg(null);
    try {
      await api("/api/startup-symbols", { method: "PUT", body: JSON.stringify({ mode: next, nse_symbols: l.nse, mcx_symbols: l.mcx }) });
      await qc.refetchQueries({ queryKey: ["startup-symbols"] });
      setDraft(null);
      setMsg({ ok: true, text: "Saved. The active group is updating now." });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : "Could not save the schedule." });
    } finally { setBusy(false); }
  };
  const pick = (m: Mode) => {
    if (m === mode) return;
    if (m === "custom") { setMsg(null); setDraft(saved.nse.length ? saved : { nse: d.indices, mcx: saved.mcx.length ? saved.mcx : d.commodities }); }
    else if (d.mode === "auto") setDraft(null);                 // custom was never saved
    else void save("auto", saved);
  };
  const custom = mode === "custom";
  const pickedStocks = d.stocks.filter((s) => lists.nse.includes(s));
  const shown = find.trim() ? d.stocks.filter((s) => s.includes(find.trim().toUpperCase())) : d.stocks;
  const at = clock(d.switch_at);
  return (
    <div className="border-b border-line py-4">
      <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
        <div>
          <div className="text-[15px] font-semibold">Session load schedule</div>
          <div className="text-[13px] text-muted">
            {custom ? "Your own instruments for each half of the day." : "Indices and commodities switch by themselves."} The order-flow chart shows only the active group. Times are IST.
          </div>
        </div>
        <fieldset disabled={busy} className="shrink-0">
          <Segmented label="Schedule mode" value={mode} onChange={pick}
            options={[{ value: "auto", label: "Automatic" }, { value: "custom", label: "Custom" }]} />
        </fieldset>
      </div>
      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        <Group icon={<Sun className="h-5 w-5" />} title="NSE indices" time={`12:00 AM – ${at}`} active={d.active_session === "NSE"}>
          {d.indices.map((s) => <Chip key={s} label={s} on={lists.nse.includes(s)} onClick={custom ? () => toggle("nse", s) : undefined} />)}
        </Group>
        <Group icon={<Moon className="h-5 w-5" />} title="MCX commodities" time={`${at} – 12:00 AM`} active={d.active_session === "MCX"}>
          {d.commodities.map((s) => <Chip key={s} label={s} on={lists.mcx.includes(s)} onClick={custom ? () => toggle("mcx", s) : undefined} />)}
        </Group>
      </div>
      {d.active_session !== "OFF" && d.group !== d.active_session && (
        <p role="status" className="mt-3 text-[12.5px] text-muted">
          Right now the group picked on the Home page is loaded instead. It returns to this schedule at the next switch, or when you pick {d.active_session === "NSE" ? "NSE Index" : "MCX"} there.
        </p>
      )}
      {custom && (
        <details className="mt-3 rounded-xl border border-line">
          <summary className="cursor-pointer px-4 py-3 text-[14px] font-semibold">
            Stocks <span className="text-[12px] font-normal text-muted">
              {pickedStocks.length ? `${pickedStocks.length} selected: ${pickedStocks.join(", ")}` : "none selected · loaded with the NSE group"}</span>
          </summary>
          <div className="px-4 pb-4">
            <label className="mb-3 flex items-center gap-2">
              <Search className="h-4 w-4 text-muted" aria-hidden />
              <input className="field w-full max-w-xs" value={find} placeholder="Find a stock" aria-label="Find a stock" onChange={(e) => setFind(e.target.value)} />
            </label>
            <div className="flex max-h-56 flex-wrap gap-2 overflow-y-auto">
              {shown.map((s) => <Chip key={s} label={s} on={lists.nse.includes(s)} onClick={() => toggle("nse", s)} />)}
              {!shown.length && <span className="text-[13px] text-muted">No stock matches “{find}”.</span>}
            </div>
          </div>
        </details>
      )}
      {(draft || busy || msg) && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {draft && <>
            <button type="button" className="btn px-4 py-1.5 text-[13px]" disabled={busy} onClick={() => save("custom", draft)}>{busy ? "Saving…" : "Save schedule"}</button>
            <button type="button" className="btn-ghost px-3 py-1.5 text-[13px]" disabled={busy} onClick={() => { setDraft(null); setMsg(null); }}>Cancel</button>
          </>}
          {msg ? <span role="status" className={`text-[12.5px] ${msg.ok ? "text-muted" : "text-down"}`}>{msg.text}</span>
            : busy && !draft ? <span role="status" className="text-[12.5px] text-muted">Saving…</span> : null}
        </div>
      )}
    </div>
  );
}
