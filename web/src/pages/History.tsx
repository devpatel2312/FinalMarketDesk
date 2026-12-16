/** /history/chain and /history/orderflow: the normal pages on a past session (replay/replay.tsx). */
import { Skeleton } from "../components/ui";
import { useConfig } from "../lib/api";
import { ReplayProvider, useReplay } from "../replay/replay";
import OptionChainPage from "./OptionChain";
import { Desk } from "./OrderFlow";

function Flow() {
  const rp = useReplay()!;
  const cfg = useConfig();
  if (!cfg.data) return <Skeleton rows={8} />;
  const symbols: string[] = [...new Set<string>([...cfg.data.indices, ...cfg.data.commodities, ...cfg.data.stocks, rp.info.symbol])];
  return <Desk key={rp.info.symbol} symbol={rp.info.symbol} symbols={symbols} onPick={(s) => rp.set({ s })} pinFromChain={null}
    strikeParam={new URLSearchParams(window.location.search).get("k")} missing={null} />;
}

export const HistoryChain = () => <ReplayProvider kind="chain"><OptionChainPage /></ReplayProvider>;
export const HistoryFlow = () => <ReplayProvider kind="orderflow"><Flow /></ReplayProvider>;
