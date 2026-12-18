/** Settings of the events + lines algo (app/algos/sr_lines.py). One set, saved in this browser, for the order-flow chart and the
 *  testing page. Points are kept per instrument: 50 points is little for BANKNIFTY and impossible for NATURALGAS. */
import { type Prefs, usePrefs } from "../lib/store";
import { Segmented } from "./ui";

const ALGO_DEFAULTS: Required<Prefs["algo"]> = { check: "both", from_level: true, from_weak: true, from_expected: true, exit_on_opposite: true, skip_minutes: 5 };
const NO_POINTS = { target_points: 0, stop_points: 0, min_space: 0 };

/** What is sent to the server; the two % are those of the chart lines and the events list. */
export function algoSettings(p: Pick<Prefs, "algo" | "algoPoints" | "weaknessBase" | "srRise">, symbol: string) {
  return { ...ALGO_DEFAULTS, ...p.algo, ...NO_POINTS, ...p.algoPoints[symbol], weakness_base: p.weaknessBase, rise: p.srRise };
}

/** Accepts what is typed while it is a number in range; on leaving the field the used value is shown. */
function Num({ label, hint, value, max, min = 0, unit, whole = false, onChange }:
  { label: string; hint: string; value: number; max: number; min?: number; unit: string; whole?: boolean; onChange: (n: number) => void }) {
  return (
    <label className="block text-[13px] text-muted">{label}
      <span className="mt-1 flex items-center gap-2"><input key={value} type="number" min={min} max={max} step={whole ? 1 : "any"} defaultValue={value} aria-label={label} className="field num w-28"
        onBlur={(e) => { const n = Number(e.target.value); if (e.target.value !== "" && n >= min && n <= max && (!whole || Number.isInteger(n))) { if (n !== value) onChange(n); } else e.target.value = String(value); }}
        onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }} /> {unit}</span>
      <span className="mt-1 block max-w-[30ch] text-[12px] leading-snug">{hint}</span></label>
  );
}

export function AlgoSettings({ symbol }: { symbol: string }) {
  const p = usePrefs(), s = algoSettings(p, symbol);
  const set = (x: Partial<Prefs["algo"]>) => p.set({ algo: { ...ALGO_DEFAULTS, ...p.algo, ...x } });
  const points = (x: Partial<typeof NO_POINTS>) => p.set({ algoPoints: { ...p.algoPoints, [symbol]: { ...NO_POINTS, ...p.algoPoints[symbol], ...x } } });
  const box = (k: "from_level" | "from_weak" | "from_expected" | "exit_on_opposite", name: string, hint: string) => (
    <label className="flex items-start gap-2 text-[13.5px]"><input type="checkbox" className="mt-1" checked={s[k]} onChange={(e) => set({ [k]: e.target.checked })} />
      <span>{name}<span className="block text-[12px] text-muted">{hint}</span></span></label>
  );
  return (
    <div className="space-y-5" data-testid="algo-settings">
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">1. Check events</legend>
        <Segmented label="Events to check" value={s.check} onChange={(check) => set({ check })} options={[{ value: "both", label: "Both sides" }, { value: "side", label: "Own side only" }]} />
        <p className="mt-2 max-w-[60ch] text-[12.5px] text-muted">{s.check === "both" ? "Buy when both the support and the resistance event are bullish, sell when both are bearish. If one is opposite: no trade."
          : "Buy at support lines when the support event is bullish. Sell at resistance lines when the resistance event is bearish. The other side is not checked."}</p>
      </fieldset>
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">2. Start a trade from</legend>
        <div className="grid gap-x-6 gap-y-2 sm:grid-cols-3">
          {box("from_level", "Support / resistance strike", "Target: the opposite strike")}
          {box("from_weak", "WTT / WTB strike", "Buy at support's WTT, sell at resistance's WTB")}
          {box("from_expected", "Expected top / bottom", "Target: the other expected line")}
        </div>
        {!s.from_level && !s.from_weak && !s.from_expected && <p role="alert" className="mt-2 text-[12.5px] text-down">Choose at least one line, or there are no trades.</p>}
      </fieldset>
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">3. Target and stop loss for {symbol}</legend>
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          <Num key={`t${symbol}`} label="Target" unit="points" max={100000} value={s.target_points} hint="0 = the target line" onChange={(n) => points({ target_points: n })} />
          <Num key={`s${symbol}`} label="Stop loss" unit="points" max={100000} value={s.stop_points} hint="0 = no stop loss" onChange={(n) => points({ stop_points: n })} />
          <Num key={`m${symbol}`} label="Space needed" unit="points" max={100000} value={s.min_space} hint="Skip when the target line is not further away than this" onChange={(n) => points({ min_space: n })} />
        </div>
        <div className="mt-3">{box("exit_on_opposite", "Close when the event turns", "A buy closes when support turns bearish, a sell when resistance turns bullish")}</div>
      </fieldset>
      <fieldset><legend className="mb-2 text-[13.5px] font-semibold">Other</legend>
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          <Num label="Skip first" unit="minutes" whole max={600} value={s.skip_minutes} hint="Volume starts at zero, so the lines jump after the open" onChange={(n) => set({ skip_minutes: n })} />
          <Num label="Taken off the WTT / WTB %" unit="%" max={75} value={s.weakness_base} hint="For the expected lines, also on the chart" onChange={(n) => p.set({ weaknessBase: n })} />
          <Num label="Previous strike must rise" unit="%" whole min={1} max={20} value={s.rise} hint="The same setting as in the events list" onChange={(n) => p.set({ srRise: n })} />
        </div>
      </fieldset>
    </div>
  );
}
