/** /history/chain and /history/orderflow: the normal pages on a past session (replay/replay.tsx). */
import { useQuery } from "@tanstack/react-query";
import { Skeleton } from "../components/ui";
import { api, useConfig } from "../lib/api";
import { ReplayProvider, useReplay } from "../replay/replay";
import OptionChainPage from "./OptionChain";
import { Desk } from "./OrderFlow";

function Flow() {
  const rp = useReplay()!;
  const cfg = useConfig();
  const td = useQuery({ queryKey: ["tdreplay-info"], enabled: rp.source === "truedata", staleTime: 60_000, queryFn: () => api<{ symbols: string[] }>("/api/tdreplay/info") });
  if (!cfg.data || (rp.source === "truedata" && !td.data)) return <Skeleton rows={8} />;
  const symbols: string[] = rp.source === "truedata" ? td.data!.symbols : [...new Set<string>([...cfg.data.indices, ...cfg.data.commodities, ...cfg.data.stocks, rp.info.symbol])];
  return <Desk key={rp.info.symbol} symbol={rp.info.symbol} symbols={symbols} onPick={(s) => rp.set({ s })} pinFromChain={null}
    strikeParam={new URLSearchParams(window.location.search).get("k")} missing={null} />;
}

export const HistoryChain = () => <ReplayProvider kind="chain"><OptionChainPage /></ReplayProvider>;
export const HistoryFlow = () => <ReplayProvider kind="orderflow"><Flow /></ReplayProvider>;
/** /truedata/chain and /truedata/orderflow: the same pages with TrueData's history only (app/td_replay.py). */
export const TrueDataChain = () => <ReplayProvider kind="chain" source="truedata"><OptionChainPage /></ReplayProvider>;
export const TrueDataFlow = () => <ReplayProvider kind="orderflow" source="truedata"><Flow /></ReplayProvider>;
