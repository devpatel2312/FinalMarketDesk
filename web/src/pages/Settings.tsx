import { useState } from "react";
import { ColumnsPanel } from "../components/chain/ColumnsPanel";
import { COLUMNS, colDef } from "../components/chain/columns";
import { PageTitle, Segmented } from "../components/ui";
import { api, useConfig } from "../lib/api";
import { FeedSettings } from "../orderflow/FeedControls";
import { clampThreshold } from "../lib/highlight";
import { applyTheme, usePrefs } from "../lib/store";

function Row({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-2 border-b border-line py-4 md:flex-row md:items-center md:justify-between">
      <div><div className="text-[15px] font-semibold">{label}</div>{hint && <div className="text-[13px] text-muted">{hint}</div>}</div>
      <div className="flex flex-wrap items-center gap-2">{children}</div>
    </div>
  );
}

export default function SettingsPage() {
  const p = usePrefs();
  const cfg = useConfig();
  const [cols, setCols] = useState(false);
  const [key, setKey] = useState("");
  const [keyMsg, setKeyMsg] = useState("");
  return (
    <div className="max-w-3xl">
      <PageTitle>Settings</PageTitle>
      <section className="panel px-5">
        <Row label="Theme">
          <Segmented label="Theme" value={p.theme} onChange={(t) => { p.set({ theme: t }); applyTheme(t); }}
            options={[{ value: "system", label: "System" }, { value: "dark", label: "Dark" }, { value: "light", label: "Light" }]} />
        </Row>
        <Row label="Order-flow expiry and strikes" hint="What the order-flow chart subscribes to. Current expiry loads one expiry only. Smart select checks every expiry and uses the highest-scoring ones. Strikes are counted around ATM, per expiry.">
          <FeedSettings />
        </Row>
        <Row label="Expected top / bottom" hint="Order-flow chart. This % is taken off the WTT / WTB percentage before the expected line is calculated. A lower number moves the line closer to the WTT / WTB strike.">
          <input type="number" min={0} max={75} value={p.weaknessBase} aria-label="Percent taken off the weakness" className="field num w-20"
            onChange={(e) => p.set({ weaknessBase: Math.min(75, Math.max(0, Number(e.target.value) || 0)) })} />
          <span className="text-[13px] text-muted">% (default 40)</span>
        </Row>
        <Row label="Highlight threshold" hint="For selected columns, cells at or above this % of the column maximum are yellow. The maximum itself is blue.">
          <input type="range" min={50} max={99} value={p.threshold} onChange={(e) => p.set({ threshold: clampThreshold(Number(e.target.value)) })}
            aria-label="Highlight threshold slider" className="w-44" />
          <input type="number" min={50} max={99} value={p.threshold} onChange={(e) => p.set({ threshold: clampThreshold(Number(e.target.value)) })}
            aria-label="Highlight threshold percent" className="field num w-20" />
          <span className="text-[13px] text-muted">%</span>
        </Row>
        <Row label="Highlights">
          <label className="flex items-center gap-2"><input type="checkbox" checked={p.highlightOn} onChange={(e) => p.set({ highlightOn: e.target.checked })} /> All</label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={p.maxOn} onChange={(e) => p.set({ maxOn: e.target.checked })} /> Highest (blue)</label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={p.nearOn} onChange={(e) => p.set({ nearOn: e.target.checked })} /> Near-highest (yellow)</label>
        </Row>
        <Row label="Highlight columns" hint="Blue/yellow fills and the % of maximum label apply only to selected columns.">
          <div className="w-full max-w-xl">
            <div className="mb-2 flex gap-2">
              <button type="button" className="btn-ghost px-3 py-1.5 text-[12px]" onClick={() => p.set({ highlightColumns: COLUMNS.filter((c) => c.highlight).map((c) => c.id) })}>Select all</button>
              <button type="button" className="btn-ghost px-3 py-1.5 text-[12px]" onClick={() => p.set({ highlightColumns: [] })}>Clear</button>
            </div>
            <div className="grid max-h-52 grid-cols-2 gap-x-4 gap-y-2 overflow-y-auto rounded-xl border border-line p-3 sm:grid-cols-3">
              {COLUMNS.filter((c) => c.highlight).map((c) => (
                <label key={c.id} className="flex items-center gap-2 text-[13px]">
                  <input type="checkbox" checked={p.highlightColumns.includes(c.id)}
                    onChange={(e) => p.set({ highlightColumns: e.target.checked
                      ? [...new Set([...p.highlightColumns, c.id])]
                      : p.highlightColumns.filter((id) => id !== c.id) })} />
                  {c.label}
                </label>
              ))}
            </div>
          </div>
        </Row>
        <Row label="Highlight colours">
          <label className="flex items-center gap-2 text-[13px]">Highest <input type="color" value={p.colorMax} onChange={(e) => p.set({ colorMax: e.target.value })} aria-label="Highest colour" /></label>
          <label className="flex items-center gap-2 text-[13px]">Near <input type="color" value={p.colorNear} onChange={(e) => p.set({ colorNear: e.target.value })} aria-label="Near-highest colour" /></label>
          <button className="btn-ghost" onClick={() => p.set({ colorMax: "#3B7BFF", colorNear: "#FFD23F" })}>Reset</button>
          <span className="flex items-center gap-2 text-[12.5px]">
            <span className="num rounded px-2 py-1 font-bold text-white" style={{ background: p.colorMax }}>100.00%</span>
            <span className="num rounded px-2 py-1 text-[#1a1400]" style={{ background: p.colorNear }}>≥ {p.threshold}%</span>
          </span>
        </Row>
        <Row label="Chain columns" hint={p.columns.map((c) => colDef(c)?.label ?? c).join(" · ")}>
          <button className="btn-ghost" onClick={() => setCols(true)}>Edit columns</button>
        </Row>
        <Row label="Strikes shown" hint="Around ATM; 0 shows every strike">
          <input type="number" min={0} max={100} value={p.strikesAround} onChange={(e) => p.set({ strikesAround: Math.max(0, Number(e.target.value) || 0) })} className="field num w-20" aria-label="Strikes around ATM" />
        </Row>
        <Row label="ATM basis" hint="Price used to pick the ATM strike and the spot divider">
          <Segmented label="Basis" value={p.basis} onChange={(v) => p.set({ basis: v })} options={[{ value: "spot", label: "Spot" }, { value: "future", label: "Future" }]} />
        </Row>
        <Row label="Chart palette">
          <Segmented label="Palette" value={p.chartPalette} onChange={(v) => p.set({ chartPalette: v })} options={[{ value: "classic", label: "Green / red" }, { value: "mono", label: "Monochrome" }]} />
        </Row>
        <Row label="Time zone" hint="Used for charts and playback clocks">
          <select className="field" value={p.tz} onChange={(e) => p.set({ tz: e.target.value })} aria-label="Time zone">
            {["Asia/Kolkata", "UTC", "Asia/Dubai", "Asia/Singapore", "Europe/London", "America/New_York"].map((z) => <option key={z}>{z}</option>)}
          </select>
        </Row>
        {(cfg.data?.auth_required || cfg.data?.admin_required) && (
          <Row label={cfg.data.admin_required ? "API / admin key" : "API key"}
            hint={cfg.data.admin_required ? "Use the admin password to save server settings. Stored as an http-only cookie." : "Required by this server. Stored as an http-only cookie."}>
            <input type="password" className="field" value={key} onChange={(e) => setKey(e.target.value)} aria-label="API key" />
            <button className="btn" onClick={() => api("/api/login", { method: "POST", body: JSON.stringify({ key }) }).then(() => { setKeyMsg("Saved"); location.reload(); }).catch((e) => setKeyMsg(e.message))}>Sign in</button>
            {keyMsg && <span className="text-[13px] text-muted">{keyMsg}</span>}
          </Row>
        )}
      </section>
      <ColumnsPanel open={cols} onClose={() => setCols(false)} />
    </div>
  );
}
