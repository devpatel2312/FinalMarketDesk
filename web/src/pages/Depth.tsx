// Updated by Codex
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { DepthArea, fmtFunds, fmtFundsCompact, Heatmap, Ladder } from "../components/depth/Depth";
import { ErrorState, PageTitle, Skeleton, Stat } from "../components/ui";
import { api, qs, usePollingInterval } from "../lib/api";
import { depthStats, type Level } from "../lib/depth";
import { indian } from "../lib/format";
import { useLive } from "../lib/live";
import { SymbolPicker } from "./Charts";

type Snap = { ts: number; bids: Level[]; asks: Level[]; ltp?: number | null };
const TEN_MIN = 10 * 60_000;

function fromArrays(r: any): Snap {
  return { ts: r.ts, ltp: r.ltp, bids: r.bid_px.map((p: number, i: number) => [p, r.bid_qty[i], r.bid_n[i]]),
    asks: r.ask_px.map((p: number, i: number) => [p, r.ask_qty[i], r.ask_n[i]]) };
}

export default function DepthPage({ crypto = false }: { crypto?: boolean }) {
  const [params, setParams] = useSearchParams();
  const id = params.get("i") ?? (crypto ? "BINANCE:SPOT:BTCUSDT" : "NSE:RELIANCE");
  const snap = useQuery({ queryKey: ["depth-snap", id], queryFn: () => api(`/api/depth/snapshot?instrument=${encodeURIComponent(id)}`),
    refetchInterval: usePollingInterval(5_000) });
  const [book, setBook] = useState<Snap | null>(null);
  const [hist, setHist] = useState<Snap[]>([]);
  const lastPush = useRef(0);
  useEffect(() => { if (snap.data) setBook({ ts: snap.data.ts, bids: snap.data.bids, asks: snap.data.asks, ltp: snap.data.ltp }); }, [snap.data]);

  // heatmap: last 10 minutes from the server (NDJSON chunks), then live appends
  useEffect(() => {
    let alive = true;
    setHist([]);
    const to = Date.now();
    fetch(`/api/depth/history?${qs({ instrument: id, from: to - TEN_MIN, to })}`, { credentials: "same-origin" }).then(async (r) => {
      if (!r.ok || !r.body) return;
      const reader = r.body.getReader();
      const dec = new TextDecoder();
      let buf = "", acc: Snap[] = [];
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let nl;
        while ((nl = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
          if (line) acc = acc.concat((JSON.parse(line) as any[]).map(fromArrays));
        }
        if (alive) setHist(acc.slice(-600));
      }
    }).catch(() => {});
    return () => { alive = false; };
  }, [id]);

  useLive("depth", id, (b: Snap) => {
    setBook(b);
    if (b.ts - lastPush.current >= 1000) {
      lastPush.current = b.ts;
      setHist((h) => [...h.filter((s) => s.ts > b.ts - TEN_MIN), b].slice(-600));
    }
  });

  const st = book ? depthStats(book.bids, book.asks) : null;
  const f = (v: number | null | undefined, d = 2) => (v === null || v === undefined ? "—" : crypto ? v.toLocaleString("en-US", { maximumFractionDigits: 4 }) : indian(v, d));
  return (
    <div>
      <PageTitle right={<SymbolPicker value={id} crypto={crypto} onPick={(i) => setParams({ i })} />}>
        {crypto ? "Crypto Market Depth" : "Market Depth"}
      </PageTitle>
      {snap.isLoading && !book ? <Skeleton rows={8} /> : snap.error && !book ? <ErrorState error={snap.error} onRetry={() => snap.refetch()} /> : book && st && (
        <>
          <div className="mb-2 grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
            <Stat label="Best bid" value={f(st.bestBid)} tone="up" />
            <Stat label="Best ask" value={f(st.bestAsk)} tone="down" />
            <Stat label="Spread" value={f(st.spread, 2)} sub={st.spreadBps !== null ? `${st.spreadBps.toFixed(2)} bps` : undefined} />
            <Stat label="Bid funds" value={fmtFundsCompact(st.bidNotional, crypto)} sub={`${fmtFunds(st.bidNotional, crypto)} notional`} tone="up" />
            <Stat label="Ask funds" value={fmtFundsCompact(st.askNotional, crypto)} sub={`${fmtFunds(st.askNotional, crypto)} notional`} tone="down" />
            <Stat label="Funds imbalance" value={`${st.notionalImbalancePct.toFixed(1)}%`} tone={st.notionalImbalancePct >= 0 ? "up" : "down"} sub="bid vs ask estimated value" />
            <Stat label="LTP" value={f(book.ltp)} />
          </div>
          <p className="mb-3 text-[12px] text-muted">Estimated notional = displayed price × quantity. Derivative notional is exposure, not margin or cash required to trade.</p>
          <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
            <Ladder bids={book.bids} asks={book.asks} crypto={crypto} levels={Math.max(book.bids.length, book.asks.length)}
              recorded={snap.data?.recorded_levels} />
            <div className="space-y-3">
              <div className="panel p-3"><h2 className="mb-2 text-[14px] font-semibold">Cumulative profile · estimated funds by price</h2><DepthArea bids={book.bids} asks={book.asks} crypto={crypto} /></div>
              <div className="panel p-3"><h2 className="mb-2 text-[14px] font-semibold">Funds heatmap · last 10 minutes</h2>
                {hist.length ? <Heatmap snaps={hist} crypto={crypto} /> : <Skeleton className="h-[260px]" />}</div>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
