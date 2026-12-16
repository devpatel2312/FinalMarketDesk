// What the order-flow feed subscribes to: expiry (current / smart select / one date) and strikes around ATM.
// Used in the chart's expiry bar (one symbol) and on the Settings page (the default; per-symbol choices can be cleared).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import type { FeedChoice, FeedPrefs, Selection } from "./types";

const STRIKES = [5, 10, 15, 20, 30, 50];
const fmtExp = (e: string) => new Date(`${e}T00:00:00Z`).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "2-digit", timeZone: "UTC" });

export const saveFeed = (body: { symbol?: string; reset?: boolean } & Partial<FeedChoice>) =>
  api<FeedPrefs & { selection: Selection | null }>("/api/orderflow/feed", { method: "PUT", body: JSON.stringify(body) });

export function ExpirySelect({ value, expiries, onChange, disabled, smart = true, className = "" }:
  { smart?: boolean; value: string; expiries: string[]; onChange: (v: string) => void; disabled?: boolean; className?: string }) {
  return (
    <select className={`field ${className}`} value={value} disabled={disabled} aria-label="Order-flow expiry" onChange={(e) => onChange(e.target.value)}>
      <option value="current">Current expiry{expiries[0] ? ` (${fmtExp(expiries[0])})` : ""}</option>
      {smart && <option value="smart">Smart select (top scoring)</option>}
      {(expiries.length > 1 || !["current", "smart"].includes(value)) && (
        <optgroup label="One expiry">
          {[...new Set([...expiries, ...(["current", "smart"].includes(value) ? [] : [value])])].sort()
            .map((e) => <option key={e} value={e}>{fmtExp(e)}</option>)}
        </optgroup>
      )}
    </select>
  );
}

export function StrikesSelect({ value, onChange, disabled, className = "" }:
  { value: number | "all"; onChange: (v: number | "all") => void; disabled?: boolean; className?: string }) {
  const opts = value === "all" || STRIKES.includes(value) ? STRIKES : [...STRIKES, value].sort((a, b) => a - b);
  return (
    <select className={`field ${className}`} value={String(value)} disabled={disabled} aria-label="Order-flow strikes"
      onChange={(e) => onChange(e.target.value === "all" ? "all" : Number(e.target.value))}>
      {opts.map((n) => <option key={n} value={n}>{n * 2} strikes ({n} above + {n} below)</option>)}
      <option value="all">All strikes</option>
    </select>
  );
}

/** Settings page: the default expiry and strikes, plus the symbols that have their own choice. */
export function FeedSettings() {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const prefs = useQuery({ queryKey: ["of-feed"], queryFn: () => api<FeedPrefs>("/api/orderflow/feed") });
  if (prefs.isError) return <span className="text-[13px] text-down">Could not load the order-flow settings.</span>;
  if (!prefs.data) return <span className="text-[13px] text-muted">Loading…</span>;
  const own = prefs.data.symbols;
  const cur = prefs.data.default;
  const save = async (body: { symbol?: string; reset?: boolean } & Partial<FeedChoice>) => {
    setBusy(true); setMsg(null);
    try {
      const r = await saveFeed(body);
      qc.setQueryData(["of-feed"], { default: r.default, symbols: r.symbols });
      setMsg({ ok: true, text: "Saved. Open charts are updated." });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : "Could not save." });
    } finally { setBusy(false); }
  };
  const describe = (c: Partial<FeedChoice>) => [
    c.expiry && (c.expiry === "current" ? "current expiry" : c.expiry === "smart" ? "smart select" : fmtExp(c.expiry)),
    c.strikes && (c.strikes === "all" ? "all strikes" : `${c.strikes * 2} strikes`)].filter(Boolean).join(", ");
  return (
    <div className="flex w-full max-w-xl flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <ExpirySelect value={cur.expiry} expiries={[]} disabled={busy} onChange={(expiry) => save({ expiry })} />
        <StrikesSelect value={cur.strikes} disabled={busy} onChange={(strikes) => save({ strikes })} />
      </div>
      <span className="text-[12px] text-muted">Applies to every instrument in the session. To use one specific date, choose it on the order-flow chart.</span>
      {cur.strikes === "all" && <span className="text-[12px] text-[#f59e0b]">All strikes uses many more 20-level depth subscriptions.</span>}
      {Object.keys(own).length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
          <span className="text-muted">Own settings:</span>
          {Object.entries(own).map(([u, c]) => (
            <span key={u} className="raised inline-flex items-center gap-1.5 rounded-full px-2 py-0.5">
              <b>{u}</b> {describe(c)}
              <button type="button" className="text-muted hover:text-ink" disabled={busy} aria-label={`Use the default for ${u}`}
                title="Use the default" onClick={() => save({ symbol: u, reset: true })}>×</button>
            </span>
          ))}
        </div>
      )}
      {(busy || msg) && <span role="status" className={`text-[12px] ${msg && !msg.ok ? "text-down" : "text-muted"}`}>{busy ? "Saving…" : msg!.text}</span>}
    </div>
  );
}
