/** Settings of the events + last expiry lines algo (app/algos/expiry_lines.py), saved in this browser.
 *  AlgoPlanForm: times, target and stop of one instrument. MoreRules: the seldom used ones. EventBoard: drag the events between bullish, not used and bearish. */
import { ArrowDown, ArrowUp, GripVertical, Minus, RotateCcw } from "lucide-react";
import { useState } from "react";
import { ALGO_EVENTS, LINE_KINDS, type AlgoEvent, type AlgoPlan, type AlgoRules, CHECKS, DEFAULT_EVENTS, MIN_TARGETS, moveEvent, planOf, rulesFor, startRules, STOPS, unusedCount, type Use, useOf } from "../lib/algo";
import { describe } from "../lib/srEvents";
import { usePrefs } from "../lib/store";
import { EventChip } from "./sr/LevelCard";
import { MultiSelect, Segmented } from "./ui";

/** Rules and plan of this instrument, with their setters. */
export function useAlgoSettings(symbol: string, mcx: boolean) {
  const p = usePrefs();
  const rules = rulesFor(p.algoRulesOf, p.algoRules, symbol), plan = planOf(p.algoPoints[symbol], mcx);
  return { symbol, rules, plan, start: startRules(symbol), settings: { ...rules, ...plan, rise: p.srRise, weakness: p.weaknessBase },
    setRules: (x: Partial<AlgoRules>) => p.set({ algoRulesOf: { ...p.algoRulesOf, [symbol]: { ...rules, ...x } } }),
    setPlan: (x: Partial<AlgoPlan>) => p.set({ algoPoints: { ...p.algoPoints, [symbol]: { ...plan, ...x } } }),
    /** both at once (a setup, or a logic that has settings in both) */
    setBoth: (r: Partial<AlgoRules>, x: Partial<AlgoPlan>) => p.set({ algoRulesOf: { ...p.algoRulesOf, [symbol]: { ...rules, ...r } }, algoPoints: { ...p.algoPoints, [symbol]: { ...plan, ...x } } }) };
}
export type AlgoApi = ReturnType<typeof useAlgoSettings>;

/** A typed number counts at once while it is in range; on leaving the field the value in use is shown. */
export function Points({ label, hint, value, unit = "points", min = 0, max = 100000, onChange }:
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

export function AlgoPlanForm({ symbol, api }: { symbol: string; api: AlgoApi }) {
  const { plan, setPlan, rules, setRules } = api;
  const advancedExit = plan.stop_pct > 0 || plan.trail_from > 0 || plan.safety_pct > 0 || plan.option_min !== 5 || plan.option_max > 0 || plan.min_target > 0;
  const time = (k: "from_time" | "to_time", label: string) => (
    <label className="block text-[13px] text-muted">{label}
      <input type="time" value={plan[k]} aria-label={label} className="field num mt-1 block w-32" onChange={(e) => e.target.value && setPlan({ [k]: e.target.value })} /></label>
  );
  return (
    <div className="space-y-4" data-testid="algo-settings">
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">Entry and target lines</legend>
        <div className="grid gap-3 md:grid-cols-2">
          <div><div className="mb-1 text-[13px] font-medium">Entry lines (choose one or more)</div>
            <MultiSelect label="Entry lines" value={rules.lines} options={LINE_KINDS} onChange={(lines) => setRules({ lines })} empty="Choose entry lines" />
            <p className="mt-1 text-[12px] text-muted">Buy uses support lines; sell uses resistance lines. Expiry lines only trigger near their matching support or resistance. Default: the nearest matching expiry line.</p></div>
          <div><div className="mb-1 text-[13px] font-medium">Target lines (choose one or more)</div>
            <MultiSelect label="Target lines" value={rules.target_lines} options={LINE_KINDS} onChange={(target_lines) => setRules({ target_lines })} empty="Choose target lines" />
            <p className="mt-1 text-[12px] text-muted">Buy targets use resistance lines; sell targets use support lines. The nearest selected line in the trade direction is used.</p></div>
        </div>
      </fieldset>
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">Trading time for {symbol}</legend>
        <div className="flex flex-wrap items-end gap-x-5 gap-y-3">{time("from_time", "From")}{time("to_time", "To")}</div>
        <p className="mt-1.5 text-[12px] text-muted">New trades start only between these times. An open trade runs on to its target or stop loss. Morning-only trading: set To to 10:15 (in the 6-month test the morning touches were the best).</p>
      </fieldset>
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">Recent opposing signals</legend>
        <div className="flex flex-wrap items-start gap-x-5 gap-y-3">
          <label className="flex items-start gap-2 text-[13px] text-muted"><input type="checkbox" className="mt-1" checked={rules.block_recent_opposite} onChange={(e) => setRules({ block_recent_opposite: e.target.checked })} />
            <span>Block trades after an opposing strong signal<span className="block text-[12px]">No buy after bearish resistance signals. No sell after bullish support signals.</span></span></label>
          {rules.block_recent_opposite && <Points label="Look back" unit="minutes" min={1} max={600} value={rules.recent_opposite_minutes} hint="2× Bearish / Blood Bath / 2× Blood Bath blocks buys; 2× Bullish / Bull Run / 2× Bull Run blocks sells." onChange={(n) => setRules({ recent_opposite_minutes: Math.round(n) })} />}
        </div>
      </fieldset>
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">Target and stop loss for {symbol}</legend>
        <div className="mb-3 text-[13px] text-muted">Target
          <div className="mt-1.5"><Segmented label="Target method" value={plan.target_mode} onChange={(target_mode) => setPlan({ target_mode, ...(target_mode === "points" && plan.target_points < 1 ? { target_points: 30 } : {}) })}
            options={[{ value: "lines", label: "Selected lines" }, { value: "points", label: "Points" }]} /></div>
          <p className="mt-1 text-[12px]">{plan.target_mode === "lines" ? "Uses the nearest selected target line in the trade direction." : "Uses this many index points or option price points, as selected below."}</p>
          {plan.target_mode === "points" && <div className="mt-2"><Points label="Target distance" unit={plan.exit_on === "index" ? "index points" : "option points"} min={1} max={100000} value={plan.target_points} hint="The trade exits when this target is reached." onChange={(target_points) => setPlan({ target_points })} /></div>}
        </div>
        <div className="mb-3 text-[13px] text-muted">Target and stop measured in
          <div className="mt-1.5"><Segmented label="Stop loss measured in" value={plan.exit_on} onChange={(exit_on) => setPlan({ exit_on })}
            options={[{ value: "option", label: "Option price" }, { value: "index", label: "Index points" }]} /></div>
          <p className="mt-1 text-[12px]">{plan.exit_on === "option" ? "Line targets use the option's estimated target price; point targets use option price points. Stops use the option bid." : "Line targets use index levels; point targets use index points. Stops use index points."}</p></div>
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          {!plan.stop_pct && <Points key={`s${symbol}`} label="Stop loss" unit={plan.exit_on === "option" ? "option points" : "points"} value={plan.stop_points} hint="0 = no stop loss" onChange={(n) => setPlan({ stop_points: n })} />}
        </div>
        <details className="mt-4 rounded-xl border border-line px-3 py-2.5">
          <summary className="cursor-pointer text-[13px] font-semibold">Advanced exit settings{advancedExit ? " (custom values active)" : ""}</summary>
          <div className="pt-3">
        <div role="radiogroup" aria-label="Stop loss as" className="mt-3 text-[13px] text-muted">Stop loss as
          <div className="mt-1.5 flex flex-wrap gap-2">{STOPS.map(({ pct, label }) => { const on = plan.stop_pct === pct; return (
            <label key={pct} className={`flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-[13.5px] ${on ? "border-accent bg-accent/10 font-semibold text-ink" : "border-line"}`}>
              <input type="radio" name="stop-as" checked={on} onChange={() => setPlan({ stop_pct: pct })} /> <span>{label}</span></label>); })}</div>
          {plan.stop_pct > 0 && <p className="mt-1 text-[12px]">{plan.exit_on === "option" ? `Stop at ${plan.stop_pct}% of the option target distance, below the price paid.` : `Stop at ${plan.stop_pct}% of the index target distance.`}</p>}
        </div>
        <div className="mt-3 text-[13px] text-muted">Trailing stop on the option
          <div className="flex flex-wrap gap-x-6 gap-y-3">
            <Points key={`tf${symbol}`} label="Start when up" unit="%" max={1000} value={plan.trail_from} hint="0 = off" onChange={(n) => setPlan({ trail_from: n })} />
            {plan.trail_from > 0 && <Points key={`tg${symbol}`} label="Then follow below the best by" unit="% points" min={1} max={1000} value={plan.trail_gap} hint="e.g. 10" onChange={(n) => setPlan({ trail_gap: n })} />}
            <Points key={`sp${symbol}`} label="Safety stop" unit="% below the price paid" max={100} value={plan.safety_pct} hint="0 = none, e.g. 30" onChange={(n) => setPlan({ safety_pct: n })} /></div>
          <p className="mt-1 text-[12px]">{plan.trail_from > 0 ? `Once the option is ${plan.trail_from}% up, the stop moves to the price paid, then stays ${plan.trail_gap}% below the best price. The selected target remains active; the trailing stop can close earlier${plan.safety_pct ? `, as can the ${plan.safety_pct}% safety stop` : ""}.` : plan.safety_pct ? `The option is sold if it falls ${plan.safety_pct}% below the price paid.` : "Off. Tested best: start at 20%, follow by 10, safety stop 30%."} Only with &ldquo;Option price&rdquo; above.</p></div>
        <div className="mt-3 text-[13px] text-muted">Option price to buy
          <div className="flex flex-wrap gap-x-6 gap-y-3">
            <Points key={`o${symbol}`} label="From" unit="₹" value={plan.option_min} hint="Cheaper options are skipped" onChange={(n) => setPlan({ option_min: n })} />
            <Points key={`x${symbol}`} label="To" unit="₹" value={plan.option_max} hint="0 = no upper limit" onChange={(n) => setPlan({ option_max: n })} /></div>
          <p className="mt-1 text-[12px]">Each trade buys the CE or PE with the highest calculated return{plan.option_max ? ` priced ₹${plan.option_min}–₹${plan.option_max}` : ` priced ₹${plan.option_min} or more`}.</p></div>
        <div role="radiogroup" aria-label="Smallest target to trade" className="mt-3 text-[13px] text-muted">Trade only these target sizes (points)
          <div className="mt-1.5 flex flex-wrap gap-2">{MIN_TARGETS.map((n) => { const on = plan.min_target === n; return (
            <label key={n} className={`flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-[13.5px] ${on ? "border-accent bg-accent/10 font-semibold text-ink" : "border-line"}`}>
              <input type="radio" name="min-target" checked={on} onChange={() => setPlan({ min_target: n })} /> <span>{n ? `${n} or more` : "Any"}</span></label>); })}</div>
          <p className="mt-1 text-[12px]">{plan.min_target ? `No trade when the target is nearer than ${plan.min_target} points.` : "Every target is traded."}</p>
        </div>
          </div>
        </details>
        {!plan.stop_points && !plan.stop_pct && <p className="mt-2 text-[12.5px] font-semibold text-ink">No stop loss in points: a trade closes at its target, {rules.exit_on_event && "when its event turns "}or at the end of the day.</p>}
      </fieldset>
    </div>
  );
}

const COLUMNS: { use: Use; title: string; hint: string; tone: string }[] = [
  { use: "bullish", title: "Bullish signal", hint: "Buy when price comes down to a line", tone: "text-up" },
  { use: "unused", title: "Not used", hint: "These events start no trade", tone: "text-muted" },
  { use: "bearish", title: "Bearish signal", hint: "Sell when price comes up to a line", tone: "text-down" },
];
const MOVE: Record<Use, { icon: typeof ArrowUp; label: string }> = {
  bullish: { icon: ArrowUp, label: "Move to bullish" }, unused: { icon: Minus, label: "Do not use" }, bearish: { icon: ArrowDown, label: "Move to bearish" } };

export function EventBoard({ api }: { api: AlgoApi }) {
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
        <h2 className="text-[15px] font-semibold">Events to trade for {api.symbol}</h2>
        <div className="min-w-[280px] max-w-[420px] flex-1"><MultiSelect key={api.symbol} label="Checks before a trade" empty="Choose at least one" options={CHECKS} value={rules.checks} onChange={(checks) => setRules({ checks })} /></div>
        {changed && <button type="button" className="ml-auto inline-flex items-center gap-1 text-[13px] text-accent hover:underline" onClick={() => setRules(DEFAULT_EVENTS)}><RotateCcw className="h-3.5 w-3.5" aria-hidden /> Reset events</button>}
      </div>
      <p className="max-w-[90ch] text-[13px] text-muted">{rules.checks.includes("delta") && <>Delta box: the last close&rsquo;s custom-delta box (from the PE to the CE 50% strike) below the price allows only sells, above it only buys, the price inside it nothing; it works on the TrueData Algo page. Every ticked check must allow the trade. </>}
        {!rules.checks.some((c) => c !== "delta") ? "No event check is ticked: the event lists below do not matter." : rules.checks.includes("both") ? "Buy when the support and the resistance event are both in the bullish list. Sell when both are in the bearish list. When support is bullish and resistance is bearish, the table below decides. When support is bearish and resistance is bullish, there is no trade."
        : `Buy when the support event is in the bullish list. Sell when the resistance event is in the bearish list. ${!rules.checks.includes("guard") ? "The other side is not checked." : "But never buy while either side is 2× Bearish, Blood Bath or 2× Blood Bath (shifted from the top), and never sell while either side is 2× Bullish, Bull Run or 2× Bull Run (shifted from the bottom)."}`} Drag an event to another list, or use its small buttons.</p>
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

/** Rules that are seldom changed. */
export function MoreRules({ api }: { api: AlgoApi }) {
  const { rules, setRules } = api;
  const on = [rules.use_new && "new events", rules.use_old && "older events", rules.use_trend && "no trade while WTT / WTB moves the other way", rules.use_game && "game of percentage", (rules.own_there || rules.own_arrived || rules.shift_wait || rules.flip_minutes || rules.stable_minutes_lv || rules.confirm) && "waiting rules", rules.shrink !== "off" && "smaller move", rules.box_target && "delta box target", rules.exit_on_event && "close when the event turns", rules.oi_shift !== "off" && "OI shift", rules.use_chain && "option chain strikes", rules.across > 1 && `${rules.across} strikes past the price`].filter(Boolean);
  return (
    <details className="panel px-4 py-3" data-testid="more-rules">
      <summary className="cursor-pointer text-[15px] font-semibold">More rules for {api.symbol} <span className="text-[13px] font-normal text-muted">{on.length ? `On: ${on.join(", ")}` : "All off"}</span></summary>
      <div className="mt-4 space-y-4">
      <label className="flex items-start gap-2 text-[13.5px]"><input type="checkbox" className="mt-1" checked={rules.use_trend} onChange={(e) => setRules({ use_trend: e.target.checked })} />
        <span>No trade while support or resistance is moving the other way<span className="block text-[12px] text-muted">No buy while either one&rsquo;s WTB % is increasing. No sell while either one&rsquo;s WTT % is increasing. Compared with {rules.trend_minutes} minutes ago.</span></span></label>
      <fieldset><legend className="mb-1 text-[13.5px] font-semibold">Waiting and confirmation <span className="font-normal text-muted">(minutes, 0 = off; sells are the mirror image of buys)</span></legend>
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          <Points label="Own side's line must be there for" unit="min" max={1000} value={rules.own_there} hint="Last expiry lines only. 375 = all day" onChange={(n) => setRules({ own_there: n })} />
          <Points label="Not when it arrived in the last" unit="min" max={600} value={rules.own_arrived} hint="Last expiry lines only" onChange={(n) => setRules({ own_arrived: n })} />
          <Points label="Wait after own level moved against" unit="min" max={600} value={rules.shift_wait} hint="Buy: support moved down" onChange={(n) => setRules({ shift_wait: n })} />
          <Points label="Allow the opposite trade for" unit="min" max={600} value={rules.flip_minutes} hint="Sell after support moved down" onChange={(n) => setRules({ flip_minutes: n })} />
          <Points label="Levels unchanged for" unit="min" max={600} value={rules.stable_minutes_lv} hint="Support and resistance strike" onChange={(n) => setRules({ stable_minutes_lv: n })} />
          <Points label="Confirm the touch after" unit="min" max={60} value={rules.confirm} hint="Enter only if still near the line" onChange={(n) => setRules({ confirm: n })} />
        </div>
        <div className="mt-3 text-[13px] text-muted">When a WTB / WTT move gets smaller
          <div className="mt-1.5"><Segmented label="When a WTB / WTT move gets smaller" value={rules.shrink} onChange={(shrink) => setRules({ shrink })}
            options={[{ value: "off", label: "Off" }, { value: "wait", label: "Don't trade" }, { value: "exit", label: "Don't trade + exit" }]} /></div>
          <p className="mt-1 text-[12px]">E.g. support WTB toward 24,500, later WTB toward 24,800: still bearish, but a smaller move. No sell until the % of the new WTB strike rises{rules.shrink === "exit" ? "; an open sell is closed when it happens" : ""}. Buys: the same with WTT.</p></div>
        <ul className="ml-4 mt-2 list-disc space-y-0.5 text-[12px] text-muted">
          <li><b>Must be there:</b> a buy at a last expiry line only when a support line (strike, WTT / WTB, expected bottom or average) stayed within about 0.15% of it the whole time.</li>
          <li><b>Arrived:</b> no buy when a support line has only just come down to it (support is moving through).</li>
          <li><b>Wait after moved:</b> no buy for these minutes after support shifted to a lower strike.</li>
          <li><b>Opposite trade:</b> for these minutes after support shifted down, a sell is allowed even if the events say buy.</li>
          <li><b>Unchanged:</b> trade only while support and resistance kept their strikes.</li>
          <li><b>Confirm:</b> after the touch, wait; enter only if the price is still near the line and every rule still allows it.</li>
        </ul>
      </fieldset>
      <label className="flex items-start gap-2 text-[13.5px]"><input type="checkbox" className="mt-1" checked={rules.box_target} onChange={(e) => setRules({ box_target: e.target.checked })} />
        <span>Target: the custom delta box line<span className="block text-[12px] text-muted">The nearest line of the custom-delta 50% boxes (CE / PE 50% strike and the other-side strike) in the trade&rsquo;s direction is the target, instead of the next line. No such line: no trade. Only on the TrueData Algo page (it needs the previous session&rsquo;s option prices, which TrueData has); on the Nubra page the next line stays the target. Tested best together with the trailing stop.</span></span></label>
      <label className="flex items-start gap-2 text-[13.5px]"><input type="checkbox" className="mt-1" checked={rules.use_game} onChange={(e) => setRules({ use_game: e.target.checked })} />
        <span>Also use the game of percentage<span className="block text-[12px] text-muted">No buy while the strongest strike below support or resistance is gaining %, no sell while one above is gaining (compared with {rules.trend_minutes} minutes ago). After support shifts down: no buy while the old support&rsquo;s % keeps falling. Support shifted down and later WTB below the new support: buys stop (see below). Sells are the mirror image.</span></span></label>
      {rules.use_game && <div className="pl-6 text-[13px] text-muted">Stopped buys (or sells) start again
        <div className="mt-1.5"><Segmented label="Stopped trades start again" value={rules.game_stop} onChange={(game_stop) => setRules({ game_stop })}
          options={[{ value: "strong", label: "When Strong again" }, { value: "falls", label: "When the % falls" }, { value: "third", label: "Stop only the 3rd time" }, { value: "day", label: "Next day" }]} /></div>
        <p className="mt-1 text-[12px]">{{ strong: "When support (for sells: resistance) is Strong again: the strike below stopped catching up.", falls: "When that WTB (for sells: WTT) % starts falling.", third: "Only when the same shift and turn happens for the 3rd time that day; then for the rest of the day.", day: "Not again today." }[rules.game_stop]}</p></div>}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
        <label className="flex items-center gap-2 text-[13.5px]"><input type="checkbox" checked={rules.use_new} onChange={(e) => setRules({ use_new: e.target.checked })} /> Use a &ldquo;Not used&rdquo; event when it is new</label>
        {rules.use_new && <Points label="Created in the last" unit="minutes" min={1} max={600} value={rules.new_minutes} hint="It counts by its own signal, then stops counting" onChange={(n) => setRules({ new_minutes: n })} />}
        <label className="flex items-center gap-2 text-[13.5px]"><input type="checkbox" checked={rules.use_old} onChange={(e) => setRules({ use_old: e.target.checked })} /> Use a &ldquo;Not used&rdquo; event when it is older</label>
        {rules.use_old && <Points label="Older than" unit="minutes" min={1} max={600} value={rules.old_minutes} hint="It counts by its own signal from then on" onChange={(n) => setRules({ old_minutes: n })} />}
      </div>
      <div>
        <label className="flex items-start gap-2 text-[13.5px]"><input type="checkbox" className="mt-1" checked={rules.exit_on_event} onChange={(e) => setRules({ exit_on_event: e.target.checked })} />
          <span>Also close when the event turns<span className="block text-[12px] text-muted">A buy closes when the support event is in the bearish list, a sell when the resistance event is in the bullish list</span></span></label>
        {rules.exit_on_event && <div className="mt-2 pl-6">
          <Points label="Wait for the entry price" unit="minutes" max={600} value={rules.turn_wait} hint="0 = close at once when the event turns" onChange={(n) => setRules({ turn_wait: n })} />
          {rules.turn_wait > 0 && <p className="mt-1.5 text-[12px] text-muted">A losing trade waits up to {rules.turn_wait} min. It closes as soon as the price is back at its buy or sell price, or when the time is over. Target and stop loss still work. If the event turns back, the trade goes on.</p>}</div>}
      </div>
      <div className="flex flex-wrap items-start gap-x-5 gap-y-2">
        <div className="text-[13.5px]">Trade with the OI shift
          <div className="mt-1.5"><Segmented label="Trade with the OI shift" value={rules.oi_shift} onChange={(oi_shift) => setRules({ oi_shift })}
            options={[{ value: "off", label: "Off" }, { value: "oi", label: "OI" }, { value: "change", label: "OI change" }, { value: "both", label: "Both" }]} /></div></div>
        {rules.oi_shift !== "off" && <Points label="Compare OI with" unit="minutes ago" min={1} max={600} value={rules.shift_minutes} hint="Early in the day: with the market open" onChange={(n) => setRules({ shift_minutes: Math.round(n) })} />}
        {rules.oi_shift !== "off" && <p className="max-w-[90ch] basis-full text-[12px] text-muted">Only buy: CE moves up (OTM), or CE is stable and PE moves up. Only sell: CE moves down, or CE is stable and PE moves down. Both: CE and PE both move to ATM, or both are stable.
          {rules.oi_shift === "change" ? " OI change is the OI added since the market opened." : rules.oi_shift === "both" ? " OI and OI change must both allow the trade. OI change is the OI added since the market opened." : ""}</p>}
      </div>
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">Strikes for the events</legend>
        <label className="block text-[13px] text-muted">Look past the price by
          <span className="mt-1 flex items-center gap-2"><select className="field num w-28" aria-label="Look past the price by" value={rules.across} onChange={(e) => setRules({ across: Number(e.target.value) })}>
            {[1, 2, 3, 4, 5].map((n) => <option key={n}>{n}</option>)}</select> {rules.across === 1 ? "strike (as in the option chain)" : "strikes"}</span></label>
        <p className="mt-1.5 text-[12px] text-muted">The events (Strong, WTT, WTB, shifts) come from these strikes. Support is the highest PE strike from {rules.across} above the price downward. Resistance is the highest CE strike from {rules.across} below the price upward.{rules.across > 1 && " The option chain still uses 1, so its levels can differ."}</p>
      </fieldset>
      <fieldset><legend className="sr-only">Option chain strikes</legend>
        <label className="flex items-start gap-2 text-[13.5px]"><input type="checkbox" className="mt-1" checked={rules.use_chain} onChange={(e) => setRules({ use_chain: e.target.checked })} />
          <span>Also check the option chain strikes<span className="block text-[12px] text-muted">{rules.use_chain ? "Buy only below the resistance strike, sell only above the support strike. The limit moves while a WTT / WTB % is increasing:" : "Off: the price may be anywhere"}</span></span></label>
        {rules.use_chain && <ul className="ml-6 mt-1.5 list-disc space-y-0.5 pl-4 text-[12px] text-muted">
          <li>Resistance WTT: no buy above the average of resistance, WTT and expected top</li>
          <li>Resistance WTB: no buy above the lower of WTB and expected top</li>
          <li>Support WTB: no sell below the average of support, WTB and expected bottom</li>
          <li>Support WTT: no sell below the higher of WTT and expected bottom</li>
        </ul>}
      </fieldset>
      </div>
    </details>
  );
}
