import type { Chain } from "./types";

/** Apply a server chain diff (changed cells only) to a chain. Returns a new chain object with
 *  new row objects only for rows that changed (cheap re-render), plus the set of changed cells. */
export function applyChainDiff(chain: Chain, diff: any): { chain: Chain; changed: Map<string, number> } {
  const changed = new Map<string, number>();       // "strike|side|field" -> direction (+1 / -1)
  const rows = chain.rows.map((r) => {
    const d = diff.rows?.[String(r.strike)];
    if (!d) return r;
    const nr = { ...r };
    for (const side of ["ce", "pe"] as const) {
      const cells = d[side];
      if (!cells) continue;
      const leg: any = { ...(r[side] ?? {}) };
      for (const [f, v] of Object.entries(cells)) {
        if (f.includes(".")) {
          const [base, g] = f.split(".");
          leg[base] = { ...(leg[base] ?? {}), [g]: v };
        } else {
          const prev = leg[f];
          if (typeof prev === "number" && typeof v === "number" && prev !== v) changed.set(`${r.strike}|${side}|${f}`, v > prev ? 1 : -1);
          leg[f] = v;
        }
      }
      nr[side] = leg;
    }
    return nr;
  });
  return {
    chain: { ...chain, ...(diff.head ?? {}), rows, totals: diff.totals ?? chain.totals,
      analytics: diff.analytics ?? chain.analytics, oi_weighted: diff.oi_weighted ?? chain.oi_weighted },
    changed,
  };
}
