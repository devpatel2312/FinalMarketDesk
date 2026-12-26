/** "Trade logics": every logic of the algo with an on / off switch, and named setups of all of them (lib/logics.ts). */
import { Save, Trash2, Upload } from "lucide-react";
import { useState } from "react";
import { LOGICS, onLogics, setupName } from "../lib/logics";
import { usePrefs } from "../lib/store";
import type { AlgoApi } from "./AlgoSettings";

const GROUPS = [["Entry", "Where trades start"], ["Filter", "What can stop a trade"], ["Waiting", "Waiting and confirmation"], ["Exit", "How a trade ends"]] as const;

export function TradeLogics({ api }: { api: AlgoApi }) {
  const { rules, plan, setBoth } = api;
  const p = usePrefs();
  const [name, setName] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const on = onLogics(rules, plan).length;
  const save = () => {
    const n = setupName(name);
    if (!n) return setMsg("Give the setup a name (up to 40 characters).");
    p.set({ algoSetups: { ...p.algoSetups, [n]: { rules, plan } } });
    setName(""); setMsg(`Saved “${n}”.`);
  };
  const setups = Object.keys(p.algoSetups).sort();
  return (
    <section aria-label="Trade logics" className="panel space-y-4 p-4" data-testid="trade-logics">
      <div className="flex flex-wrap items-baseline gap-x-3">
        <h2 className="text-[15px] font-semibold">Trade logics for {api.symbol}</h2>
        <span className="text-[13px] text-muted">{on} of {LOGICS.length} on · switch a logic on or off; its detailed settings stay in its own panel</span>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        {GROUPS.map(([g, title]) => (
          <div key={g}>
            <h3 className="mb-1.5 text-[13.5px] font-semibold">{title}</h3>
            <ul className="space-y-1">{LOGICS.filter((l) => l.group === g).map((l) => {
              const is = l.on(rules, plan);
              return (
                <li key={l.id} className={`flex items-start gap-2.5 rounded-lg border px-2.5 py-1.5 ${is ? "border-accent/60 bg-accent/5" : "border-line"}`}>
                  <input type="checkbox" className="mt-1" aria-label={l.name} checked={is} disabled={!l.set}
                    onChange={(e) => { const c = l.set!(e.target.checked); setBoth(c.rules ?? {}, c.plan ?? {}); }} />
                  <span className="text-[13px]"><b className={is ? "text-ink" : "text-muted"}>{l.name}</b>{!l.set && <span className="text-muted"> (always on)</span>}
                    <span className="block text-[12px] text-muted">{l.what} · <i>{l.where}</i></span></span>
                </li>);
            })}</ul>
          </div>))}
      </div>
      <div className="border-t border-line pt-3">
        <h3 className="mb-1.5 text-[13.5px] font-semibold">Saved setups</h3>
        <p className="mb-2 text-[12px] text-muted">A setup keeps every logic and setting of this page (lines, times, target, stops, events and all rules). Load it into any instrument.</p>
        <div className="flex flex-wrap items-center gap-2">
          <input className="field w-56" placeholder="Name, e.g. NIFTY morning" aria-label="Setup name" value={name} maxLength={40}
            onChange={(e) => { setName(e.target.value); setMsg(null); }} onKeyDown={(e) => { if (e.key === "Enter") save(); }} />
          <button type="button" className="btn-ghost !flex items-center gap-1.5" onClick={save}><Save className="h-4 w-4" aria-hidden /> Save current as setup</button>
          {msg && <span role="status" className="text-[12.5px] text-muted">{msg}</span>}
        </div>
        {setups.length > 0 && <ul className="mt-2 flex flex-wrap gap-2">{setups.map((n) => (
          <li key={n} className="flex items-center gap-1 rounded-lg border border-line px-2 py-1 text-[13px]">
            <b>{n}</b> <span className="text-[12px] text-muted">({onLogics(p.algoSetups[n].rules, p.algoSetups[n].plan).length} on)</span>
            <button type="button" className="ml-1 inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-accent hover:bg-raised" title={`Load “${n}” into ${api.symbol}`}
              onClick={() => { setBoth(p.algoSetups[n].rules, p.algoSetups[n].plan); setMsg(`Loaded “${n}” into ${api.symbol}.`); }}><Upload className="h-3.5 w-3.5" aria-hidden /> Load</button>
            <button type="button" className="rounded px-1 py-0.5 text-muted hover:bg-raised hover:text-down" title={`Delete “${n}”`} aria-label={`Delete ${n}`}
              onClick={() => { const { [n]: _, ...rest } = p.algoSetups; p.set({ algoSetups: rest }); setMsg(`Deleted “${n}”.`); }}><Trash2 className="h-3.5 w-3.5" aria-hidden /></button>
          </li>))}</ul>}
      </div>
    </section>
  );
}
