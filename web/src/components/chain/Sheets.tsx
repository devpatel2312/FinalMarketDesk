import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../lib/api";
import { indian, timeIST } from "../../lib/format";
import type { Chain } from "../../lib/types";
import { CandleChart } from "../chart/CandleChart";
import { MiniBars, MiniLine } from "../chart/Mini";
import { useReplay } from "../../replay/replay";
import { Ladder } from "../depth/Depth";
import { ErrorState, Segmented, Sheet, Skeleton } from "../ui";


export function IvSheet({ open, onClose, chain }: { open: boolean; onClose: () => void; chain: Chain }) {
  return (
    <Sheet open={open} onClose={onClose} title={`IV skew · ${chain.symbol} ${chain.expiry}`} wide>
      <MiniLine marker={chain.basis_price} xFmt={(x) => indian(x)} series={[
        { name: "Call IV", color: "#22C55E", points: chain.rows.map((r) => [r.strike, r.ce?.iv ?? null]) },
        { name: "Put IV", color: "#EF4444", points: chain.rows.map((r) => [r.strike, r.pe?.iv ?? null]) },
      ]} />
      <p className="mt-3 text-[13px] text-muted">Red dashed line: {chain.basis} price. IV in %.</p>
    </Sheet>
  );
}

export function PcrSheet({ open, onClose, chain }: { open: boolean; onClose: () => void; chain: Chain }) {
  return (
    <Sheet open={open} onClose={onClose} title={`PCR · ${chain.symbol} ${chain.expiry}`} wide>
      <div className="mb-4 flex gap-6 text-[15px]">
        <span>OI PCR <b className="num">{chain.analytics?.pcr?.toFixed(3) ?? "—"}</b></span>
        <span>Volume PCR <b className="num">{chain.analytics?.pcr_volume?.toFixed(3) ?? "—"}</b></span>
        <span>Max pain <b className="num">{chain.analytics?.max_pain ? indian(chain.analytics.max_pain) : "—"}</b></span>
      </div>
      <h3 className="mb-2 text-[14px] font-semibold">By strike (PE OI / CE OI, capped at 5)</h3>
      <MiniBars bars={(chain.analytics?.pcr_by_strike ?? []).map((b) => ({ x: b.strike, y: b.pcr }))} marker={chain.atm} xFmt={(x) => indian(x)} />
    </Sheet>
  );
}

export function StrikePanel({ chain, strike, onClose }: { chain: Chain; strike: number | null; onClose: () => void }) {
  const [side, setSide] = useState<"ce" | "pe">("ce");
  const row = chain.rows.find((r) => r.strike === strike);
  const leg = row?.[side];
  const rp = useReplay();
  const past = useQuery({ queryKey: ["replay-option", rp?.key, rp?.t, strike, side], enabled: !!rp && strike !== null, placeholderData: (prev) => prev,
    queryFn: () => api<{ points: [number, number | null][]; bid: number | null; ask: number | null }>(`/api/replay/option?${rp!.q({ strike, side })}`) });
  const depth = useQuery({ queryKey: ["depth", leg?.id], enabled: !!leg && !rp, refetchInterval: 2000,
    queryFn: () => api(`/api/depth/snapshot?instrument=${encodeURIComponent(leg!.id)}`) });
  const greekRows = ["ltp", "oi", "iv", "delta", "gamma", "theta", "vega"];
  return (
    <Sheet open={strike !== null} onClose={onClose} title={`${chain.symbol} ${chain.expiry} · ${strike}`} wide>
      <Link to={rp ? rp.to("orderflow", { k: strike }) : `/orderflow?s=${encodeURIComponent(chain.symbol)}&e=${encodeURIComponent(chain.expiry)}&k=${strike}`}
        className="raised mb-3 inline-flex items-center gap-1.5 px-3 py-1.5 text-[13px] font-semibold text-accent">Show on order-flow chart →</Link>
      <div className="mb-4"><Segmented label="Side" value={side} onChange={setSide} options={[{ value: "ce", label: "Call (CE)" }, { value: "pe", label: "Put (PE)" }]} /></div>
      {!leg ? <div className="text-muted">No contract on this side.</div> : <>
        <div className="panel mb-4 p-2">{rp
          ? <MiniLine xFmt={(x) => timeIST(x, "Asia/Kolkata", false)} series={[{ name: `${strike} ${side.toUpperCase()}`, color: side === "ce" ? "#22C55E" : "#EF4444", points: past.data?.points ?? [] }]} />
          : <CandleChart instrument={leg.id} tf="1m" height={300} compact />}</div>
        <h3 className="mb-2 text-[14px] font-semibold">Greeks</h3>
        <div className="panel mb-4 grid grid-cols-2 gap-x-6 gap-y-1 px-4 py-3 text-[14px] sm:grid-cols-4">
          {greekRows.map((g) => (
            <div key={g} className="flex justify-between gap-3">
              <span className="font-medium uppercase text-muted">{g}</span>
              <span className="num">{indian((leg as any)[g] ?? null, g === "gamma" ? 5 : g === "delta" ? 4 : g === "oi" ? 0 : 2)}</span>
            </div>
          ))}
        </div>
        <h3 className="mb-2 text-[14px] font-semibold">Market depth</h3>
        {rp ? (
          <div className="panel px-4 py-3 text-[14px]">
            <span className="mr-6">Best bid <b className="num text-up">{past.data?.bid != null ? indian(past.data.bid, 2) : "—"}</b></span>
            <span>Best ask <b className="num text-down">{past.data?.ask != null ? indian(past.data.ask, 2) : "—"}</b></span>
            <p className="mt-1.5 text-[12.5px] text-muted">Nubra keeps no past order-book quantities, so only the best prices are known.</p>
          </div>
        ) : depth.isLoading ? <Skeleton rows={6} /> : depth.error ? <ErrorState error={depth.error} onRetry={() => depth.refetch()} /> :
          <Ladder bids={depth.data.bids} asks={depth.data.asks} levels={depth.data.levels} />}
      </>}
    </Sheet>
  );
}
