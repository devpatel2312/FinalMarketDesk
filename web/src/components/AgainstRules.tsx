/** "When the other side is against the trade": per direction, which events end it for the day, after how many minutes it ends, and
 *  against which events it may trade while they are stable or lose control (giving_way() and Run._refused in app/algos/expiry_lines.py). */
import { RotateCcw } from "lucide-react";
import { useState } from "react";
import { againstEvents, type AlgoEvent, canBeFriendly, losingControl, pull, toggled } from "../lib/algo";
import { describe } from "../lib/srEvents";
import { type AlgoApi, Points } from "./AlgoSettings";
import { EventChip } from "./sr/LevelCard";
import { Segmented } from "./ui";

const TRADES = [
  { side: "S", way: "sell", title: "Sell at resistance", when: "while support is bullish", tone: "text-down" },
  { side: "R", way: "buy", title: "Buy at support", when: "while resistance is bearish", tone: "text-up" }] as const;
type Trade = (typeof TRADES)[number];

export function AgainstRules({ api }: { api: AlgoApi }) {
  const { rules, setRules } = api;
  const [own, setOwn] = useState(rules.day_minutes !== 30 && rules.day_minutes !== 60);
  const day = !rules.use_day ? "off" : own ? "own" : String(rules.day_minutes);
  const { never_today, friendly, decreasing, use_stable, or_stable, stable_minutes, use_day, day_minutes } = api.start;
  const changed = never_today.join() !== rules.never_today.join() || [...friendly].sort().join() !== [...rules.friendly].sort().join() || [...decreasing].sort().join() !== [...rules.decreasing].sort().join() || use_stable !== rules.use_stable || or_stable !== rules.or_stable || stable_minutes !== rules.stable_minutes || use_day !== rules.use_day;
  const pickDay = (x: string) => { setOwn(x === "own"); setRules(x === "off" ? { use_day: false } : { use_day: true, ...(x === "own" ? {} : { day_minutes: Number(x) }) }); };

  const table = (t: Trade) => (
    <div key={t.side} className="min-w-0 rounded-xl border border-line p-3" data-testid={`against-${t.way}`}>
      <h3 className="text-[14px]"><b className={t.tone}>{t.title}</b> <span className="text-muted">{t.when}</span></h3>
      <div className="-mx-3 overflow-x-auto px-3"><table className="mt-2 w-full text-[13px]">
        <thead className="text-left align-bottom text-[12px] text-muted"><tr><th className="pb-1.5 pr-2 font-semibold">{t.side === "S" ? "Support" : "Resistance"} event</th>
          <th className="w-[92px] px-1 pb-1.5 text-center font-semibold">No {t.way} for the day once it appears</th>
          {rules.checks.includes("both") && <th className="w-[84px] px-1 pb-1.5 text-center font-semibold">Friendly to {t.way} against</th>}
          {rules.checks.includes("both") && <th className="w-[88px] px-1 pb-1.5 text-center font-semibold">Only if % is decreasing</th>}</tr></thead>
        <tbody>{againstEvents(rules, t.side).map((e) => row(t, e))}</tbody>
      </table></div>
    </div>
  );
  const row = (t: Trade, e: AlgoEvent) => {
    const never = rules.never_today.includes(e.id), ok = canBeFriendly(e), on = ok && rules.friendly.includes(e.id), name = describe(e).name, falling = ok && rules.decreasing.includes(e.id);
    const box = (label: string, checked: boolean, disabled: boolean, list: "friendly" | "decreasing") => (
      <td className="text-center">{ok ? <input type="checkbox" className="h-4 w-4" checked={checked} disabled={disabled} aria-label={`${name}: ${label}`} onChange={() => setRules({ [list]: toggled(rules[list], e.id) })} /> : <span className="text-muted">—</span>}</td>);
    const hint = never || !rules.checks.includes("both") ? null : falling ? `Only if ${pull(e)} is decreasing${rules.or_stable ? ` or stable for ${rules.stable_minutes} min` : ""}` : on ? `Losing control: ${losingControl(e)}` : `Never ${t.way} against it`;
    return (
      <tr key={e.id} className="border-t border-line">
        <td className="py-1.5 pr-2"><EventChip e={e} />{hint && <span className="mt-0.5 block text-[11.5px] leading-snug text-muted">{hint}</span>}</td>
        <td className="text-center"><input type="checkbox" className="h-4 w-4" checked={never} aria-label={`${name}: no ${t.way} for the day once it appears`} onChange={() => setRules({ never_today: toggled(rules.never_today, e.id) })} /></td>
        {rules.checks.includes("both") && box(`friendly to ${t.way} against`, on && !never && !falling, never || falling, "friendly")}
        {rules.checks.includes("both") && box("only if % is decreasing", falling && !never, never, "decreasing")}
      </tr>
    );
  };
  return (
    <section aria-label="When the other side is against the trade" className="panel space-y-4 p-4" data-testid="against-rules">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <h2 className="text-[15px] font-semibold">When the other side is against the trade for {api.symbol}</h2>
        {changed && <button type="button" className="ml-auto inline-flex items-center gap-1 text-[13px] text-accent hover:underline" onClick={() => { setOwn(false); setRules({ never_today, friendly, decreasing, use_stable, or_stable, stable_minutes, use_day, day_minutes }); }}><RotateCcw className="h-3.5 w-3.5" aria-hidden /> Reset</button>}
      </div>
      <div className="grid gap-3 lg:grid-cols-2">{TRADES.map(table)}</div>
      <div className="grid gap-x-8 gap-y-4 md:grid-cols-2">
        <div className="text-[13.5px]"><div className="font-semibold">Stop for the day after a long opposite signal</div>
          <div className="mt-1.5"><Segmented label="Stop for the day after" value={day} onChange={pickDay} options={[{ value: "off", label: "Off" }, { value: "30", label: "30 min" }, { value: "60", label: "60 min" }, { value: "own", label: "Other" }]} /></div>
          {day === "own" && <div className="mt-2"><Points label="Opposite signal for" unit="minutes" min={1} max={600} value={rules.day_minutes} hint="" onChange={(n) => setRules({ day_minutes: n })} /></div>}
          <p className="mt-1.5 text-[12px] text-muted">{rules.use_day ? `No more sells today once support was bullish for ${rules.day_minutes} minutes. No more buys once resistance was bearish for ${rules.day_minutes} minutes. All times of the day are added together.` : "Off: a long opposite signal does not end a direction."}</p></div>
        {rules.checks.includes("both") ? <div className="text-[13.5px]"><div className="font-semibold">Trade against a friendly event when</div>
          <label className="mt-1.5 flex items-center gap-2"><input type="checkbox" checked disabled /> it is losing control</label>
          <label className="mt-1 flex items-center gap-2"><input type="checkbox" checked={rules.use_stable} onChange={(e) => setRules({ use_stable: e.target.checked })} /> or it is stable for {rules.trend_minutes} minutes</label>
          <div className="mt-3 font-semibold">&ldquo;Only if % is decreasing&rdquo;</div>
          <label className="mt-1.5 flex items-center gap-2"><input type="checkbox" checked={rules.or_stable} onChange={(e) => setRules({ or_stable: e.target.checked })} /> or it is stable for {rules.stable_minutes} minutes</label>
          <p className="mt-1 text-[12px] text-muted">Buy: resistance must not be pulled to lower strikes. Sell: support must not be pulled to higher strikes.</p>
          <div className="mt-2 flex flex-wrap gap-x-6 gap-y-3"><Points label="Decreasing over the last" unit="minutes" min={1} max={600} value={rules.trend_minutes} hint="Also for losing control" onChange={(n) => setRules({ trend_minutes: Math.round(n) })} />
            {rules.or_stable && <Points label="Stable for" unit="minutes" min={1} max={600} value={rules.stable_minutes} hint="A change of 1% or less is stable" onChange={(n) => setRules({ stable_minutes: Math.round(n) })} />}</div></div>
          : <p className="text-[12.5px] text-muted">Friendly and decreasing are used only with &ldquo;Both sides&rdquo; above.</p>}
      </div>
    </section>
  );
}
