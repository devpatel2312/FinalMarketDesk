/** Settings of the events + last expiry lines algo (app/algos/expiry_lines.py), saved in this browser.
 *  AlgoPlanForm: times, target and stop of one instrument. EventBoard: drag the events between bullish, not used and bearish. */
import { ArrowDown, ArrowUp, GripVertical, Minus, RotateCcw } from "lucide-react";
import { useState } from "react";
import { ALGO_EVENTS, type AlgoEvent, type AlgoPlan, type AlgoRules, DEFAULT_EVENTS, DEFAULT_RULES, MIN_TARGETS, moveEvent, planOf, STOPS, unusedCount, type Use, useOf } from "../lib/algo";
import { describe } from "../lib/srEvents";
import { usePrefs } from "../lib/store";
import { EventChip } from "./sr/LevelCard";
import { Segmented } from "./ui";

/** Rules (for all instruments) and plan (of this one), with their setters. */
export function useAlgoSettings(symbol: string, mcx: boolean) {
  const p = usePrefs();
  const rules: AlgoRules = { ...DEFAULT_RULES, ...p.algoRules }, plan = planOf(p.algoPoints[symbol], mcx);
  return { rules, plan, settings: { ...rules, ...plan, rise: p.srRise },
    setRules: (x: Partial<AlgoRules>) => p.set({ algoRules: { ...rules, ...x } }),
    setPlan: (x: Partial<AlgoPlan>) => p.set({ algoPoints: { ...p.algoPoints, [symbol]: { ...plan, ...x } } }) };
}
type Api = ReturnType<typeof useAlgoSettings>;

/** A typed number counts at once while it is in range; on leaving the field the value in use is shown. */
function Points({ label, hint, value, unit = "points", min = 0, max = 100000, onChange }:
  { label: string; hint: string; value: number; unit?: string; min?: number; max?: number; onChange: (n: number) => void }) {
  const [text, setText] = useState<string | null>(null);              // what is being typed, null = not editing
  const type = (t: string) => { setText(t); const n = Number(t); if (t !== "" && n >= min && n <= max && n !== value) onChange(n); };
  return (
    <label className="block text-[13px] text-muted">{label}
      <span className="mt-1 flex items-center gap-2"><input type="number" min={min} max={max} step="any" value={text ?? value} aria-label={label} className="field num w-28"
        onChange={(e) => type(e.target.value)} onBlur={() => setText(null)} onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }} /> {unit}</span>
      <span className="mt-1 block text-[12px]">{hint}</span></label>
  );
}

export function AlgoPlanForm({ symbol, api }: { symbol: string; api: Api }) {
  const { plan, setPlan, rules, setRules } = api;
  const time = (k: "from_time" | "to_time", label: string) => (
    <label className="block text-[13px] text-muted">{label}
      <input type="time" value={plan[k]} aria-label={label} className="field num mt-1 block w-32" onChange={(e) => e.target.value && setPlan({ [k]: e.target.value })} /></label>
  );
  return (
    <div className="space-y-4" data-testid="algo-settings">
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">Trading time for {symbol}</legend>
        <div className="flex flex-wrap items-end gap-x-5 gap-y-3">{time("from_time", "From")}{time("to_time", "To")}</div>
        <p className="mt-1.5 text-[12px] text-muted">New trades start only between these times. An open trade runs on to its target or stop loss.</p>
      </fieldset>
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">Strikes for the events</legend>
        <label className="block text-[13px] text-muted">Look past the price by
          <span className="mt-1 flex items-center gap-2"><select className="field num w-28" aria-label="Look past the price by" value={rules.across} onChange={(e) => setRules({ across: Number(e.target.value) })}>
            {[1, 2, 3, 4, 5].map((n) => <option key={n}>{n}</option>)}</select> {rules.across === 1 ? "strike (as in the option chain)" : "strikes"}</span></label>
        <p className="mt-1.5 text-[12px] text-muted">The events (Strong, WTT, WTB, shifts) come from these strikes. Trades start at the last expiry lines. Support is the highest PE strike from {rules.across} above the price downward. Resistance is the highest CE strike from {rules.across} below the price upward.{rules.across > 1 && " The option chain still uses 1, so its levels can differ."}</p>
      </fieldset>
      <fieldset><legend className="sr-only">Option chain strikes</legend>
        <label className="flex items-start gap-2 text-[13.5px]"><input type="checkbox" className="mt-1" checked={rules.use_chain} onChange={(e) => setRules({ use_chain: e.target.checked })} />
          <span>Also check the option chain strikes<span className="block text-[12px] text-muted">{rules.use_chain ? "Buy only below the resistance strike. Sell only above the support strike." : "Off: only the last expiry lines are support and resistance"}</span></span></label>
      </fieldset>
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">Target and stop loss for {symbol}</legend>
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          <Points key={`t${symbol}`} label="Target" value={plan.target_points} hint="0 = the next line" onChange={(n) => setPlan({ target_points: n })} />
          {!plan.stop_pct && <Points key={`s${symbol}`} label="Stop loss" value={plan.stop_points} hint="0 = no stop loss" onChange={(n) => setPlan({ stop_points: n })} />}
        </div>
        <div role="radiogroup" aria-label="Stop loss as" className="mt-3 text-[13px] text-muted">Stop loss as
          <div className="mt-1.5 flex flex-wrap gap-2">{STOPS.map(({ pct, label }) => { const on = plan.stop_pct === pct; return (
            <label key={pct} className={`flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-[13.5px] ${on ? "border-accent bg-accent/10 font-semibold text-ink" : "border-line"}`}>
              <input type="radio" name="stop-as" checked={on} onChange={() => setPlan({ stop_pct: pct })} /> <span>{label}</span></label>); })}</div>
          {plan.stop_pct > 0 && <p className="mt-1 text-[12px]">A target {plan.target_points || 60} points away gives a stop loss of {(plan.target_points || 60) * plan.stop_pct / 100} points.</p>}
        </div>
        <div className="mt-3"><Points key={`o${symbol}`} label="Cheapest option to buy" unit="₹" value={plan.option_min} hint="Each trade buys the CE or PE with the highest calculated return. Cheaper options are skipped." onChange={(n) => setPlan({ option_min: n })} /></div>
        <div role="radiogroup" aria-label="Smallest target to trade" className="mt-3 text-[13px] text-muted">Trade only these target sizes (points)
          <div className="mt-1.5 flex flex-wrap gap-2">{MIN_TARGETS.map((n) => { const on = plan.min_target === n; return (
            <label key={n} className={`flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-[13.5px] ${on ? "border-accent bg-accent/10 font-semibold text-ink" : "border-line"}`}>
              <input type="radio" name="min-target" checked={on} onChange={() => setPlan({ min_target: n })} /> <span>{n ? `${n} or more` : "Any"}</span></label>); })}</div>
          <p className="mt-1 text-[12px]">{plan.min_target ? `No trade when the target is nearer than ${plan.min_target} points.` : "Every target is traded."}</p>
        </div>
        {!plan.stop_points && !plan.stop_pct && <p className="mt-2 text-[12.5px] font-semibold text-ink">No stop loss: a losing trade stays open until its target or the end of the day.</p>}
        <label className="mt-3 flex items-start gap-2 text-[13.5px]"><input type="checkbox" className="mt-1" checked={rules.exit_on_event} onChange={(e) => setRules({ exit_on_event: e.target.checked })} />
          <span>Also close when the event turns<span className="block text-[12px] text-muted">A buy closes when the support event is in the bearish list, a sell when the resistance event is in the bullish list</span></span></label>
        {rules.exit_on_event && <div className="mt-2 pl-6">
          <Points label="Wait for the entry price" unit="minutes" max={600} value={rules.turn_wait} hint="0 = close at once when the event turns" onChange={(n) => setRules({ turn_wait: n })} />
          {rules.turn_wait > 0 && <p className="mt-1.5 text-[12px] text-muted">A losing trade waits up to {rules.turn_wait} min. It closes as soon as the price is back at its buy or sell price, or when the time is over. Target and stop loss still work. If the event turns back, the trade goes on.</p>}</div>}
      </fieldset>
    </div>
  );
}

/** giving_way() in app/algos/expiry_lines.py, in words. */
const DISAGREE: { title: string; rows: [string, string][] }[] = [
  { title: "Sell at resistance although support is bullish", rows: [
    ["Strong", "only if a lower strike's % is increasing and no higher strike's is"],
    ["WTT", "only if the WTT % is stable or decreasing"],
    ["Shifted from Bottom", "not if a higher strike's % is increasing or the old strike is fading"],
    ["(Strong) Shifted from Bottom", "only if a lower strike's % is increasing and no higher strike's is"],
    ["(WTT) Shifted from Bottom or Top", "never"]] },
  { title: "Buy at support although resistance is bearish", rows: [
    ["Strong", "only if a higher strike's % is increasing and no lower strike's is"],
    ["WTB", "only if the WTB % is stable or decreasing"],
    ["Shifted from Top", "not if a lower strike's % is increasing or the old strike is fading"],
    ["(Strong) Shifted from Top", "only if a higher strike's % is increasing and no lower strike's is"],
    ["(WTB) Shifted from Bottom or Top", "never"]] },
];

const COLUMNS: { use: Use; title: string; hint: string; tone: string }[] = [
  { use: "bullish", title: "Bullish signal", hint: "Buy when price comes down to a line", tone: "text-up" },
  { use: "unused", title: "Not used", hint: "These events start no trade", tone: "text-muted" },
  { use: "bearish", title: "Bearish signal", hint: "Sell when price comes up to a line", tone: "text-down" },
];
const MOVE: Record<Use, { icon: typeof ArrowUp; label: string }> = {
  bullish: { icon: ArrowUp, label: "Move to bullish" }, unused: { icon: Minus, label: "Do not use" }, bearish: { icon: ArrowDown, label: "Move to bearish" } };

export function EventBoard({ api }: { api: Api }) {
  const { rules, setRules } = api;
  const [drag, setDrag] = useState<string | null>(null);
  const [over, setOver] = useState<Use | null>(null);
  const put = (id: string, to: Use) => setRules(moveEvent(rules, id, to));
  const changed = ALGO_EVENTS.some((e) => useOf(rules, e.id) !== useOf(DEFAULT_EVENTS, e.id));
  const card = (e: AlgoEvent, use: Use) => (
    <li key={e.id} draggable data-event={e.id}
      onDragStart={(x) => { x.dataTransfer.setData("text/plain", e.id); x.dataTransfer.effectAllowed = "move"; setDrag(e.id); }}
      onDragEnd={() => { setDrag(null); setOver(null); }}
      className={`flex cursor-grab items-center gap-1.5 rounded-lg border border-line bg-surface px-1.5 py-1.5 active:cursor-grabbing ${drag === e.id ? "opacity-40" : ""}`}>
      <GripVertical className="h-4 w-4 shrink-0 text-muted" aria-hidden />
      <div className="min-w-0 flex-1"><EventChip e={e} />
        <div className="flex items-center"><span className="ml-1 mr-auto text-[11.5px] text-muted">{describe(e).signal}</span>
      {COLUMNS.filter((c) => c.use !== use).map((c) => {
        const m = MOVE[c.use], Icon = m.icon;
        return (
          <button key={c.use} type="button" title={m.label} aria-label={`${describe(e).name}: ${m.label}`} onClick={() => put(e.id, c.use)}
            className={`grid h-6 w-8 shrink-0 place-items-center rounded-md hover:bg-raised ${c.tone}`}><Icon className="h-4 w-4" aria-hidden /></button>
        );
      })}
        </div>
      </div>
    </li>
  );
  return (
    <section aria-label="Events to trade" className="panel space-y-3 p-4" data-testid="event-board">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2 className="text-[15px] font-semibold">Events to trade</h2>
        <Segmented label="Events to check" value={rules.check} onChange={(check) => setRules({ check })} options={[{ value: "both", label: "Both sides" }, { value: "side", label: "Own side only" }, { value: "guard", label: "Own side, not against a run" }]} />
        {changed && <button type="button" className="ml-auto inline-flex items-center gap-1 text-[13px] text-accent hover:underline" onClick={() => setRules(DEFAULT_EVENTS)}><RotateCcw className="h-3.5 w-3.5" aria-hidden /> Reset events</button>}
      </div>
      <p className="max-w-[90ch] text-[13px] text-muted">{rules.check === "both" ? "Buy when the support and the resistance event are both in the bullish list. Sell when both are in the bearish list. When support is bullish and resistance is bearish, trade only if the other side is getting weak (see below). When support is bearish and resistance is bullish, there is no trade."
        : `Buy when the support event is in the bullish list. Sell when the resistance event is in the bearish list. ${rules.check === "side" ? "The other side is not checked." : "But never buy while either side is 2× Bearish, Blood Bath or 2× Blood Bath (shifted from the top), and never sell while either side is 2× Bullish, Bull Run or 2× Bull Run (shifted from the bottom)."}`} Drag an event to another list, or use its small buttons.</p>
      {rules.check === "both" && <details className="max-w-[90ch] text-[13px] text-muted" data-testid="disagree-rules"><summary className="cursor-pointer font-semibold text-ink">When support is bullish and resistance is bearish</summary>
        <div className="mt-2 grid gap-x-8 gap-y-3 sm:grid-cols-2">{DISAGREE.map(({ title, rows }) => <div key={title}><div className="font-semibold text-ink">{title}</div>
          <dl className="mt-1 space-y-1">{rows.map(([event, when]) => <div key={event}><dt className="inline font-semibold">{event}: </dt><dd className="inline">{when}</dd></div>)}</dl></div>)}</div>
        <p className="mt-2">&ldquo;Increasing&rdquo; compares the strongest strike above or below the level with {rules.trend_minutes} minutes ago, or with the moment the level moved if that is later. A change of 1% or less is stable.</p></details>}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
        <label className="flex items-center gap-2 text-[13.5px]"><input type="checkbox" checked={rules.use_new} onChange={(e) => setRules({ use_new: e.target.checked })} /> Use a &ldquo;Not used&rdquo; event when it is new</label>
        {rules.use_new && <Points label="Created in the last" unit="minutes" min={1} max={600} value={rules.new_minutes} hint="It counts by its own signal, then stops counting" onChange={(n) => setRules({ new_minutes: n })} />}
        <label className="flex items-center gap-2 text-[13.5px]"><input type="checkbox" checked={rules.use_old} onChange={(e) => setRules({ use_old: e.target.checked })} /> Use a &ldquo;Not used&rdquo; event when it is older</label>
        {rules.use_old && <Points label="Older than" unit="minutes" min={1} max={600} value={rules.old_minutes} hint="It counts by its own signal from then on" onChange={(n) => setRules({ old_minutes: n })} />}
      </div>
      <div className="flex flex-wrap items-start gap-x-5 gap-y-2">
        <label className="flex items-start gap-2 text-[13.5px]"><input type="checkbox" className="mt-1" checked={rules.use_trend} onChange={(e) => setRules({ use_trend: e.target.checked })} />
          <span>No trade while support or resistance is moving the other way<span className="block text-[12px] text-muted">No buy while either one is trying to move to the bottom (WTB % increasing). No sell while either one is trying to move to the top (WTT % increasing). A stable or decreasing % is traded.</span></span></label>
        {(rules.use_trend || rules.check === "both") && <Points label="Compare with" unit="minutes ago" min={1} max={600} value={rules.trend_minutes} hint="Early in the day: with the market open" onChange={(n) => setRules({ trend_minutes: Math.round(n) })} />}
      </div>
      <div className="flex flex-wrap items-start gap-x-5 gap-y-2">
        <label className="flex items-start gap-2 text-[13.5px]"><input type="checkbox" className="mt-1" checked={rules.use_day} onChange={(e) => setRules({ use_day: e.target.checked })} />
          <span>Stop one direction for the whole day<span className="block text-[12px] text-muted">No more sells today once support and resistance were both bullish for this long. No more buys today once both were bearish for this long.</span></span></label>
        {rules.use_day && <Points label="Both against the trade for" unit="minutes" min={1} max={600} value={rules.day_minutes} hint="All times of the day since the open added together" onChange={(n) => setRules({ day_minutes: n })} />}
      </div>
      <div className="flex flex-wrap items-start gap-x-5 gap-y-2">
        <div className="text-[13.5px]">Trade with the OI shift
          <div className="mt-1.5"><Segmented label="Trade with the OI shift" value={rules.oi_shift} onChange={(oi_shift) => setRules({ oi_shift })}
            options={[{ value: "off", label: "Off" }, { value: "oi", label: "OI" }, { value: "change", label: "OI change" }, { value: "both", label: "Both" }]} /></div></div>
        {rules.oi_shift !== "off" && <Points label="Compare OI with" unit="minutes ago" min={1} max={600} value={rules.shift_minutes} hint="Early in the day: with the market open" onChange={(n) => setRules({ shift_minutes: Math.round(n) })} />}
        {rules.oi_shift !== "off" && <p className="max-w-[90ch] basis-full text-[12px] text-muted">Only buy: CE moves up (OTM), or CE is stable and PE moves up. Only sell: CE moves down, or CE is stable and PE moves down. Both: CE and PE both move to ATM, or both are stable.
          {rules.oi_shift === "change" ? " OI change is the OI added since the market opened." : rules.oi_shift === "both" ? " OI and OI change must both allow the trade. OI change is the OI added since the market opened." : ""}</p>}
      </div>
      <div className="grid gap-3 lg:grid-cols-3">
        {COLUMNS.map((c) => {
          const here = ALGO_EVENTS.filter((e) => useOf(rules, e.id) === c.use);
          return (
            <div key={c.use} data-testid={`drop-${c.use}`} onDragOver={(x) => { if (drag) { x.preventDefault(); setOver(c.use); } }}
              onDragLeave={(x) => { if (!x.currentTarget.contains(x.relatedTarget as Node)) setOver(null); }}
              onDrop={(x) => { x.preventDefault(); const id = x.dataTransfer.getData("text/plain") || drag; if (id) put(id, c.use); setDrag(null); setOver(null); }}
              className={`min-h-[120px] rounded-xl border-2 border-dashed p-2.5 transition-colors ${over === c.use ? "border-accent bg-accent/10" : "border-line bg-raised"}`}>
              <div className={`flex items-baseline gap-2 text-[14px] font-bold ${c.tone}`}>{c.title} <span className="num text-[12px]">{here.length}</span></div>
              <div className="mb-2 text-[12px] text-muted">{(c.use === "unused" && unusedCount(rules)) || c.hint}</div>
              {(["S", "R"] as const).map((side) => {
                const l = here.filter((e) => e.side === side);
                return l.length > 0 && <div key={side} className="mb-2"><div className="mb-1 text-[12px] font-semibold text-muted">{side === "S" ? "Support" : "Resistance"}</div>
                  <ul className="space-y-1.5">{l.map((e) => card(e, c.use))}</ul></div>;
              })}
              {!here.length && <p className="py-6 text-center text-[13px] text-muted">Drop events here</p>}
            </div>
          );
        })}
      </div>
    </section>
  );
}
