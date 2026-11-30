import { GitCompare, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { CandleChart, type Indicator } from "../components/chart/CandleChart";
import { PageTitle, Segmented } from "../components/ui";
import { api } from "../lib/api";
import type { Instrument } from "../lib/types";

const TFS = ["1s", "5s", "15s", "30s", "1m", "3m", "5m", "15m", "30m", "1h", "1d"];
const IND: { id: Indicator; label: string }[] = [
  { id: "sma", label: "SMA" }, { id: "ema", label: "EMA" }, { id: "vwap", label: "VWAP" }, { id: "rsi", label: "RSI" }, { id: "bb", label: "Bollinger" },
];

export function SymbolPicker({ value, onPick, crypto }: { value: string; onPick: (id: string) => void; crypto: boolean }) {
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<Instrument[]>([]);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!q.trim()) { setHits([]); return; }
    const t = setTimeout(() => api<Instrument[]>(`/api/search?q=${encodeURIComponent(q)}&limit=20`)
      .then((r) => setHits(r.filter((i) => (i.exchange === "BINANCE") === crypto && (!crypto || i.kind !== "option")))).catch(() => setHits([])), 150);
    return () => clearTimeout(t);
  }, [q, crypto]);
  return (
    <div className="relative">
      <label className="raised flex items-center gap-2 px-3 py-1.5">
        <Search className="h-4 w-4 text-muted" aria-hidden />
        <input aria-label="Symbol search" value={open ? q : value} onFocus={() => { setOpen(true); setQ(""); }}
          onBlur={() => setTimeout(() => setOpen(false), 150)} onChange={(e) => setQ(e.target.value)}
          placeholder={crypto ? "BTCUSDT, ETH…" : "NIFTY, RELIANCE, NIFTY FUT, 24500 CE…"} className="num w-64 bg-transparent text-[14px] outline-none md:w-80" />
      </label>
      {open && hits.length > 0 && (
        <ul className="panel absolute z-30 mt-1 max-h-80 w-full overflow-y-auto p-1" role="listbox">
          {hits.map((h) => (
            <li key={h.instrument_id}>
              <button className="flex w-full justify-between rounded-lg px-3 py-2 text-left hover:bg-raised" onMouseDown={() => { onPick(h.instrument_id); setOpen(false); }}>
                <span className="num truncate text-[13px]">{h.instrument_id}</span><span className="ml-2 shrink-0 text-[11px] text-muted">{h.kind} · {h.update_style}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function ChartsPage({ crypto = false }: { crypto?: boolean }) {
  const [params, setParams] = useSearchParams();
  const first = params.get("i") ?? (crypto ? "BINANCE:SPOT:BTCUSDT" : "NSE:NIFTY");
  const [layout, setLayout] = useState<"1" | "2" | "4">("1");
  const nav = useNavigate();
  const [ids, setIds] = useState<string[]>([first, crypto ? "BINANCE:PERP:BTCUSDT" : "NSE:BANKNIFTY", crypto ? "BINANCE:SPOT:ETHUSDT" : "BSE:SENSEX", crypto ? "BINANCE:SPOT:SOLUSDT" : "NSE:FINNIFTY"]);
  const [active, setActive] = useState(0);
  const [tf, setTf] = useState("1m");
  const [ind, setInd] = useState<Indicator[]>(["vwap"]);
  useEffect(() => { setIds((x) => [first, ...x.slice(1)]); }, [first]);
  const n = Number(layout);
  const height = n === 1 ? 600 : n === 2 ? 520 : 380;
  return (
    <div>
      <PageTitle right={<Segmented label="Layout" value={layout} onChange={setLayout} options={[{ value: "1", label: "1" }, { value: "2", label: "2" }, { value: "4", label: "4" }]} />}>
        {crypto ? "Crypto Charts" : "Charts"}
      </PageTitle>
      <div className="panel mb-3 flex flex-wrap items-center gap-2 p-2.5">
        <SymbolPicker value={ids[active]} crypto={crypto} onPick={(id) => {
          setIds((x) => x.map((v, i) => (i === active ? id : v)));
          if (active === 0) setParams({ i: id });
        }} />
        <button className="btn py-1.5" data-testid="charts-compare" title="Compare this instrument with others"
          onClick={() => nav(`/compare?${new URLSearchParams({ s: ids.slice(0, n).join(","), range: "today", tf: "1m" })}`)}>
          <GitCompare className="h-4 w-4" /> Compare
        </button>
        <div className="flex flex-wrap gap-1" role="radiogroup" aria-label="Timeframe">
          {TFS.map((t) => <button key={t} role="radio" aria-checked={tf === t} className="chip" aria-pressed={tf === t} onClick={() => setTf(t)}>{t}</button>)}
        </div>
        <div className="flex flex-wrap gap-1">
          {IND.map((i) => (
            <button key={i.id} className="chip" aria-pressed={ind.includes(i.id)}
              onClick={() => setInd((x) => (x.includes(i.id) ? x.filter((y) => y !== i.id) : [...x, i.id]))}>{i.label}</button>
          ))}
        </div>
      </div>
      <div className={`grid gap-3 ${n === 1 ? "" : n === 2 ? "xl:grid-cols-2" : "md:grid-cols-2"}`}>
        {ids.slice(0, n).map((id, i) => (
          <div key={i} className={`panel p-2 ${n > 1 && active === i ? "ring-2 ring-accent" : ""}`} onClick={() => setActive(i)}>
            <CandleChart instrument={id} tf={tf} indicators={ind} height={height} />
          </div>
        ))}
      </div>
      <p className="mt-3 text-[12.5px] text-muted">
        {crypto ? "Binance trades (aggTrade) - every trade." : "Index & stock data are ~1 s snapshots from Nubra (not exchange tick-by-tick); futures & options update on every trade/quote."}
        {" "}Scroll left to load older candles (max 5,000 per chart).
      </p>
    </div>
  );
}
