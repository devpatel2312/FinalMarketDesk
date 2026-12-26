/** The simulated option orders of one tested day (app/algo_options.py): waiting, bought, sold and cancelled ones. */
import { type ReactNode, useState } from "react";
import { type AlgoOrder, CANCELLED, type OptionResult, orderGroup, type OrderGroup, RESULT } from "../lib/algo";
import { indian } from "../lib/format";
import { Segmented } from "./ui";

const num = (v: number) => indian(v, 2);
const sign = (v: number) => (v > 0 ? "+" : v < 0 ? "−" : "");
export const percent = (v: number, digits = 2) => `${sign(v)}${Math.abs(v).toFixed(digits)}%`;
export const rupees = (v: number) => `${sign(v)}₹${indian(Math.abs(v), 2)}`;
const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "");

export function OrderList({ orders, open, time }: { orders: AlgoOrder[]; open: OptionResult | null; time: (t: number) => ReactNode }) {
  const [show, setShow] = useState<"all" | OrderGroup>("all");
  const count = (g: OrderGroup) => orders.filter((o) => orderGroup(o) === g).length;
  const rows = orders.filter((o) => show === "all" || orderGroup(o) === show);
  return (
    <details className="mt-2" data-testid="orders">
      <summary className="cursor-pointer font-semibold">Option orders <span className="font-normal text-muted">{orders.length} placed · {count("executed")} executed · {count("cancelled")} cancelled{count("waiting") ? ` · ${count("waiting")} waiting` : ""}</span></summary>
      <div className="mt-2"><Segmented label="Orders to show" value={show} onChange={setShow}
        options={[{ value: "all", label: "All" }, { value: "waiting", label: "Waiting" }, { value: "executed", label: "Executed" }, { value: "cancelled", label: "Cancelled" }]} /></div>
      {!rows.length ? <p className="mt-2 text-muted">No such orders.</p> :
        <div className="-mx-4 mt-2 max-h-[480px] overflow-auto px-4">
          <table className="w-full min-w-[980px]">
            <thead className="sticky top-0 bg-surface text-left text-[12px] text-muted"><tr>
              <th className="py-1.5 pr-3">Placed</th><th className="pr-3">Buy</th><th className="pr-3">When price is at</th>
              <th className="pr-3 text-right" title="Calculated price of the option when the market is at the line">Expected buy</th>
              <th className="pr-3 text-right" title="Calculated price of the option at the target, if that is only reached at the close (time value lost)">Expected at target</th>
              <th className="pr-3 text-right" title="Time value lost by the close if the market stands still, Rs per unit">Theta to close</th>
              <th className="pr-3 text-right" title="Fair price (IV of the strikes next to it) against the ask: + = undervalued">Value</th>
              <th className="pr-3">Status</th><th className="pr-3 text-right">Bought</th><th className="pr-3 text-right">Sold</th><th className="text-right">Profit / loss</th></tr></thead>
            <tbody>{rows.map((o) => {
              const r = o.status === "OPEN" && open?.id === o.id ? open : o.pct !== null && o.money !== null && o.sold !== null ? { pct: o.pct, money: o.money, sold: o.sold } : null;
              return (
                <tr key={o.id} className={`border-t border-line ${o.status === "CANCELLED" ? "text-muted" : ""}`}>
                  <td className="py-1.5 pr-3">{time(o.placed)}</td>
                  <td className="whitespace-nowrap pr-3 font-semibold"><span className="num">{indian(o.strike, o.strike % 1 ? 2 : 0)}</span> <span className={o.type === "CE" ? "text-up" : "text-down"}>{o.type}</span></td>
                  <td className="num pr-3">{num(o.line)}</td>
                  <td className="num pr-3 text-right">{num(o.price)}</td>
                  <td className="num pr-3 text-right">{num(o.aim)} <span className="text-[12px]">({percent(o.aim_pct, 1)})</span></td>
                  <td className="num pr-3 text-right">{o.theta == null ? "—" : `−${num(o.theta)}`}</td>
                  <td className={`num pr-3 text-right ${tone(o.value_pct ?? 0)}`}>{o.value_pct == null ? "—" : percent(o.value_pct, 1)}</td>
                  <td className="pr-3">{o.status === "WAITING" ? "Waiting" : o.status === "OPEN" ? <b className="text-accent">Open</b>
                    : o.status === "SOLD" ? <b>{RESULT[o.reason as keyof typeof RESULT]}</b> : <>Cancelled: {CANCELLED(o.reason)}</>}
                    {o.ended !== null && <span className="text-[12px]"> · {time(o.ended)}</span>}</td>
                  <td className="pr-3 text-right">{o.paid !== null && o.bought !== null ? <>{time(o.bought)} <b className="num">{num(o.paid)}</b></> : "—"}</td>
                  <td className="num pr-3 text-right">{r ? num(r.sold) : "—"}</td>
                  <td className={`num text-right font-bold ${r ? tone(r.pct) : ""}`}>{r ? <>{percent(r.pct)} <span className="block text-[11.5px] font-normal">{rupees(r.money)}</span></> : "—"}</td>
                </tr>);
            })}</tbody>
          </table>
        </div>}
    </details>
  );
}
