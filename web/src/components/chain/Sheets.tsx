import { useQuery } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, RotateCcw } from "lucide-react";
import { useMemo, useState } from "react";
import { api, fetchInWorker, qs } from "../../lib/api";
import { indian, signed } from "../../lib/format";
import { DEFAULT_CALL_COLUMNS, usePrefs } from "../../lib/store";
import type { Chain } from "../../lib/types";
import { CandleChart } from "../chart/CandleChart";
import { MiniBars, MiniLine } from "../chart/Mini";
import { Ladder } from "../depth/Depth";
import { ErrorState, Segmented, Sheet, Skeleton } from "../ui";
import { COL, COLUMNS } from "./columns";

export function ColumnsSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { columns, set, baseline } = usePrefs();
  const move = (i: number, d: number) => {
    const c = [...columns];
    const j = i + d;
    if (j < 0 || j >= c.length) return;
    [c[i], c[j]] = [c[j], c[i]];
    set({ columns: c });
  };
  const groups = [...new Set(COLUMNS.map((c) => c.group))];
  return (
    <Sheet open={open} onClose={onClose} title="Columns">
      <div className="mb-4 flex items-center justify-between gap-3">
        <span className="text-[13px] font-semibold text-muted">Greek-change baseline</span>
        <Segmented label="Baseline" value={baseline} onChange={(v) => set({ baseline: v })}
          options={[{ value: "open", label: "Day open" }, { value: "prev", label: "Previous close" }]} />
      </div>
      <h3 className="mb-2 text-[13px] font-semibold uppercase tracking-wide text-muted">Shown (call side, outward → strike; puts mirror)</h3>
      <ol className="mb-5 space-y-1.5">
        {columns.map((id, i) => (
          <li key={id} className="raised flex items-center gap-2 px-3 py-2">
            <span className="flex-1 text-[14px] font-medium">{COL[id]?.label ?? id}</span>
            <button className="icon-btn" aria-label={`Move ${COL[id]?.label} up`} onClick={() => move(i, -1)}><ArrowUp className="h-4 w-4" /></button>
            <button className="icon-btn" aria-label={`Move ${COL[id]?.label} down`} onClick={() => move(i, 1)}><ArrowDown className="h-4 w-4" /></button>
            <button className="btn-ghost" onClick={() => set({ columns: columns.filter((c) => c !== id) })}>Remove</button>
          </li>
        ))}
      </ol>
      {groups.map((g) => (
        <div key={g} className="mb-4">
          <h3 className="mb-2 text-[13px] font-semibold uppercase tracking-wide text-muted">{g}</h3>
          <div className="flex flex-wrap gap-2">
            {COLUMNS.filter((c) => c.group === g).map((c) => {
              const on = columns.includes(c.id);
              return (
                <button key={c.id} className="chip" aria-pressed={on}
                  onClick={() => set({ columns: on ? columns.filter((x) => x !== c.id) : [...columns, c.id] })}>{c.label}</button>
              );
            })}
          </div>
        </div>
      ))}
      <button className="btn-ghost" onClick={() => set({ columns: DEFAULT_CALL_COLUMNS })}><RotateCcw className="h-4 w-4" /> Reset to default</button>
    </Sheet>
  );
}

export function IvSheet({ open, onClose, chain }: { open: boolean; onClose: () => void; chain: Chain }) {
  return (
    <Sheet open={open} onClose={onClose} title={`IV skew · ${chain.symbol} ${chain.expiry}`} wide>
      <MiniLine marker={chain.basis_price} xFmt={(x) => indian(x)} series={[
        { name: "Call IV", color: "#22C55E", points: chain.rows.map((r) => [r.strike, r.ce?.iv ?? null]) },
        { name: "Put IV", color: "#EF4444", points: chain.rows.map((r) => [r.strike, r.pe?.iv ?? null]) },
      ]} />
      <p className="mt-3 text-[13px] text-muted">Red dashed line: {chain.basis} price. IV in %.</p>
      <h3 className="mb-2 mt-6 text-[14px] font-semibold">Intrinsic vs time value (calls)</h3>
      <MiniLine xFmt={(x) => indian(x)} yFmt={(y) => indian(y, 0)} series={[
        { name: "Intrinsic", color: "#3B7BFF", points: chain.rows.map((r) => [r.strike, r.ce?.intrinsic ?? null]) },
        { name: "Time value", color: "#F59E0B", points: chain.rows.map((r) => [r.strike, r.ce?.time_value ?? null]) },
      ]} />
    </Sheet>
  );
}

export function PcrSheet({ open, onClose, chain }: { open: boolean; onClose: () => void; chain: Chain }) {
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  const hist = useQuery({
    queryKey: ["pcr-hist", chain.symbol, chain.expiry, today], enabled: open && !chain.symbol.match(/^(BTC|ETH)$/),
    queryFn: () => fetchInWorker(`/api/history/chain?${qs({ symbol: chain.symbol, expiry: chain.expiry, date: today, res: 60 })}`),
    staleTime: 60_000,
  });
  const overTime = useMemo(() => {
    const h = hist.data;
    if (!h) return [];
    const times = new Map<number, { ce: number; pe: number }>();
    for (const c of h.contracts) {
      const sr = h.series[c.id];
      (sr?.t ?? []).forEach((t: number, i: number) => {
        const e = times.get(t) ?? { ce: 0, pe: 0 };
        if (c.type === "CE") e.ce += sr.oi?.[i] ?? 0; else e.pe += sr.oi?.[i] ?? 0;
        times.set(t, e);
      });
    }
    return [...times.entries()].sort((a, b) => a[0] - b[0]).map(([t, e]) => [t, e.ce ? e.pe / e.ce : null] as [number, number | null]);
  }, [hist.data]);
  return (
    <Sheet open={open} onClose={onClose} title={`PCR · ${chain.symbol} ${chain.expiry}`} wide>
      <div className="mb-4 flex gap-6 text-[15px]">
        <span>OI PCR <b className="num">{chain.analytics?.pcr?.toFixed(3) ?? "—"}</b></span>
        <span>Volume PCR <b className="num">{chain.analytics?.pcr_volume?.toFixed(3) ?? "—"}</b></span>
      </div>
      <h3 className="mb-2 text-[14px] font-semibold">By strike (PE OI / CE OI, capped at 5)</h3>
      <MiniBars bars={(chain.analytics?.pcr_by_strike ?? []).map((b) => ({ x: b.strike, y: b.pcr }))} marker={chain.atm} xFmt={(x) => indian(x)} />
      <h3 className="mb-2 mt-6 text-[14px] font-semibold">Over time (today, 1-minute)</h3>
      {hist.isLoading ? <Skeleton className="h-48" /> : hist.error ? <ErrorState error={hist.error} onRetry={() => hist.refetch()} /> :
        <MiniLine series={[{ name: "OI PCR", color: "#3B7BFF", points: overTime }]} xFmt={(t) => new Date(t).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" })} yFmt={(y) => y.toFixed(2)} />}
    </Sheet>
  );
}

export function StrikePanel({ chain, strike, onClose, crypto }: { chain: Chain; strike: number | null; onClose: () => void; crypto: boolean }) {
  const [side, setSide] = useState<"ce" | "pe">("ce");
  const row = chain.rows.find((r) => r.strike === strike);
  const leg = row?.[side];
  const depth = useQuery({ queryKey: ["depth", leg?.id], enabled: !!leg, refetchInterval: 2000,
    queryFn: () => api(`/api/depth/snapshot?instrument=${encodeURIComponent(leg!.id)}`) });
  const greekRows = ["ltp", "oi", "iv", "delta", "gamma", "theta", "vega"];
  return (
    <Sheet open={strike !== null} onClose={onClose} title={`${chain.symbol} ${chain.expiry} · ${strike}`} wide>
      <div className="mb-4"><Segmented label="Side" value={side} onChange={setSide} options={[{ value: "ce", label: "Call (CE)" }, { value: "pe", label: "Put (PE)" }]} /></div>
      {!leg ? <div className="text-muted">No contract on this side.</div> : <>
        <div className="panel mb-4 p-2"><CandleChart instrument={leg.id} tf="1m" height={300} compact /></div>
        <h3 className="mb-2 text-[14px] font-semibold">Greeks change</h3>
        <div className="panel mb-4 overflow-x-auto">
          <table className="num w-full text-[14px]">
            <thead className="bg-raised text-[13px] text-muted"><tr><th className="px-3 py-2 text-left">Field</th><th className="px-3 text-right">Now</th>
              <th className="px-3 text-right">Day open</th><th className="px-3 text-right">Δ open</th><th className="px-3 text-right">Prev close</th><th className="px-3 text-right">Δ prev</th></tr></thead>
            <tbody>
              {greekRows.map((g) => {
                const dec = g === "gamma" ? 5 : g === "delta" ? 4 : g === "oi" ? 0 : 2;
                const now = (leg as any)[g];
                const o = leg.chg_from_open?.[g], pv = leg.chg_from_prev?.[g];
                return (
                  <tr key={g} className="border-t border-line">
                    <td className="px-3 py-2 font-sans font-medium uppercase">{g}</td>
                    <td className="px-3 text-right">{indian(now, dec)}</td>
                    <td className="px-3 text-right text-muted">{indian(leg.day_open?.[g] ?? null, dec)}</td>
                    <td className={`px-3 text-right ${o ? (o > 0 ? "text-up" : "text-down") : ""}`}>{signed(o, dec)}</td>
                    <td className="px-3 text-right text-muted">{indian(leg.prev_close?.[g] ?? null, dec)}</td>
                    <td className={`px-3 text-right ${pv ? (pv > 0 ? "text-up" : "text-down") : ""}`}>{signed(pv, dec)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <h3 className="mb-2 text-[14px] font-semibold">Market depth</h3>
        {depth.isLoading ? <Skeleton rows={6} /> : depth.error ? <ErrorState error={depth.error} onRetry={() => depth.refetch()} /> :
          <Ladder bids={depth.data.bids} asks={depth.data.asks} crypto={crypto} levels={depth.data.levels} />}
      </>}
    </Sheet>
  );
}
