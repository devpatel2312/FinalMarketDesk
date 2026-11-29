import { useWindowVirtualizer } from "@tanstack/react-virtual";
import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { fmtPill } from "../../lib/analytics";
import { indian, pct as fmtPct } from "../../lib/format";
import { type ColumnStats, columnStats, mark, percentOfMax } from "../../lib/highlight";
import { usePrefs } from "../../lib/store";
import { findLevels, type Level, type Levels } from "../../lib/levels";
import { aggregate } from "../../lib/totals";
import type { Chain, Row } from "../../lib/types";
import { COL, type ColDef, type Ctx, GREEK_CHANGE } from "./columns";

const CELL_W = 122;
const STRIKE_W = 128;
const ROW_H = 56;

interface Props {
  chain: Chain;
  rows: Row[];
  columns: string[];
  flash: Map<string, number>;
  flashSeq: number;
  onStrike: (strike: number) => void;
  grouping?: "indian" | "intl";
  showDivider?: boolean;
  stickyTop?: number;            // px from the top where the column header sticks (height of the page's sticky block)
  centerKey?: string;            // change it to re-centre the spot line (e.g. entering / leaving full view)
}

type Item = { type: "row"; row: Row; index: number } | { type: "spot" };

export function fmtNum(v: number | null, decimals: number, grouping: "indian" | "intl") {
  if (v === null || v === undefined) return "—";
  return grouping === "indian" ? indian(v, decimals)
    : v.toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
}

export function ChainTable({ chain, rows, columns, flash, flashSeq, onStrike, grouping = "indian", showDivider = true, stickyTop = 0, centerKey = "" }: Props) {
  const p = usePrefs();
  const defs = columns.map((c) => COL[c]).filter(Boolean) as ColDef[];
  const callDefs = defs;                       // left -> strike
  const putDefs = [...defs].reverse();         // strike -> right (mirror)
  const spot = chain.basis_price;
  const hl = { enabled: p.highlightOn, maxOn: p.maxOn, nearOn: p.nearOn, threshold: p.threshold };

  // support / resistance (+ WTT / WTB) for the OI and Volume columns, over the whole chain
  const levels = useMemo(() => findLevels(chain.rows, chain.atm, p.threshold), [chain.rows, chain.atm, p.threshold]);

  // per-column stats over the visible strikes
  const stats = useMemo(() => {
    const out: Record<string, ColumnStats> = {};
    for (const side of ["ce", "pe"] as const) {
      for (const d of defs) {
        if (!d.highlight) continue;
        out[`${side}|${d.id}`] = columnStats(rows.map((r) => {
          const v = d.get(r[side], ctxOf(r.strike, side));
          return typeof v === "number" ? v : null;
        }));
      }
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, columns.join(","), p.baseline]);

  function ctxOf(strike: number, side: "ce" | "pe"): Ctx {
    return { strike, side, baseline: p.baseline, analytics: chain.analytics };
  }

  const items: Item[] = useMemo(() => {
    const out: Item[] = [];
    let placed = !showDivider || spot === null;
    rows.forEach((r, index) => {
      if (!placed && r.strike > spot!) { out.push({ type: "spot" }); placed = true; }
      out.push({ type: "row", row: r, index });
    });
    if (!placed) out.push({ type: "spot" });
    return out;
  }, [rows, spot, showDivider]);

  // The page scrolls (not the table): rows are virtualised against the window.
  const bodyRef = useRef<HTMLDivElement>(null);
  const headRef = useRef<HTMLDivElement>(null);
  const footRef = useRef<HTMLDivElement>(null);
  const [margin, setMargin] = useState(0);
  useLayoutEffect(() => {
    const el = bodyRef.current;
    if (!el) return;
    // measuring forces a layout: coalesce bursts of resize notifications into one read per frame
    let raf = 0;
    const measure = () => setMargin(Math.round(el.getBoundingClientRect().top + window.scrollY));
    const schedule = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; measure(); }); };
    measure();
    const ro = new ResizeObserver(schedule);
    ro.observe(document.body);
    return () => { ro.disconnect(); cancelAnimationFrame(raf); };
  }, []);
  const virt = useWindowVirtualizer({
    count: items.length, scrollMargin: margin,
    estimateSize: (i) => (items[i].type === "spot" ? 30 : ROW_H), overscan: 12,
  });
  // header + totals sit outside the horizontal scroller (so they can stick to the page); keep them aligned
  const syncX = () => {
    const x = bodyRef.current?.scrollLeft ?? 0;
    if (headRef.current) headRef.current.scrollLeft = x;
    if (footRef.current) footRef.current.scrollLeft = x;
  };

  // centre the spot line once per chain (symbol/expiry/basis) or strike-window change
  const centredFor = useRef("");
  useEffect(() => {
    const key = `${chain.symbol}|${chain.expiry}|${chain.basis}|${rows.length}|${centerKey}`;
    if (centredFor.current === key || !items.length || !margin) return;
    const i = items.findIndex((it) => it.type === "spot");
    if (i < 0) return;
    centredFor.current = key;
    // wait for layout to settle (a phone entering full view switches to a wider viewport first)
    // (not cancelled on re-render: live ticks re-run this effect every second)
    window.setTimeout(() => {
      const top = (bodyRef.current?.getBoundingClientRect().top ?? 0) + window.scrollY;
      window.scrollTo({ top: Math.max(0, top + i * ROW_H - (window.innerHeight + stickyTop) / 2) });
    }, 250);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chain.symbol, chain.expiry, chain.basis, rows.length, items, margin, centerKey]);

  const width = (callDefs.length + putDefs.length) * CELL_W + STRIKE_W;
  // columns keep a minimum width (horizontal scroll on small screens) and stretch to fill wide ones
  const col = `minmax(${CELL_W}px, 1fr)`;
  const template = `${callDefs.map(() => col).join(" ")} ${STRIKE_W}px ${putDefs.map(() => col).join(" ")}`;
  const fill = { width: "100%", minWidth: width };
  const greekChg = defs.some((d) => GREEK_CHANGE.has(d.id));
  const ow = chain.oi_weighted?.[p.baseline];

  const head = (
    <div className="grid border-b border-line bg-raised text-[13px] font-semibold" style={{ gridTemplateColumns: template, ...fill }}>
      {callDefs.map((d) => <div key={`hc-${d.id}`} className="px-2 py-2.5 text-right text-up/90">{d.label}</div>)}
      <div className="strike-grad sticky left-0 right-0 z-10 px-2 py-2.5 text-center text-[13px] font-bold">STRIKE</div>
      {putDefs.map((d) => <div key={`hp-${d.id}`} className="px-2 py-2.5 text-left text-down/90">{d.label}</div>)}
    </div>
  );

  const footCell = (side: "ce" | "pe", d: ColDef) => {
    if (!d.agg) return <span className="text-muted">—</span>;
    const v = aggregate(rows.map((r) => { const x = d.get(r[side], ctxOf(r.strike, side)); return typeof x === "number" ? x : null; }), d.agg);
    return (
      <span className={`num ${d.signed && v ? (v > 0 ? "text-up" : "text-down") : ""}`}>
        {d.kind === "pct" ? fmtPct(v) : fmtNum(v, d.decimals, grouping)}
        {d.agg === "avg" && <span className="ml-1 text-[10px] font-semibold text-muted">avg</span>}
      </span>
    );
  };
  const net = chain.totals?.pe_ce_oi_chg ?? null;

  return (
    <div className="panel" role="table" aria-label="Option chain" aria-rowcount={rows.length}>
      {/* column header: sticks to the top of the page, under the top bar */}
      <div ref={headRef} className="sticky z-20 overflow-hidden rounded-t-[14px]" style={{ top: stickyTop }}>{head}</div>
      <div ref={bodyRef} onScroll={syncX} className="overflow-x-auto overflow-y-hidden">
        <div style={{ ...fill, height: virt.getTotalSize(), position: "relative" }}>
          {virt.getVirtualItems().map((vi) => {
            const it = items[vi.index];
            const style = { position: "absolute" as const, top: 0, left: 0, ...fill, transform: `translateY(${vi.start - margin}px)`, height: vi.size };
            if (it.type === "spot") {
              return (
                <div key="spot" role="row" aria-label={`Spot ${spot}`} style={{ ...style, gridTemplateColumns: template }} className="relative grid items-center">
                  <div aria-hidden className="pointer-events-none absolute inset-x-0 top-1/2 h-[2px] -translate-y-1/2 bg-down" />
                  <div className="relative flex items-center px-2" style={{ gridColumn: `span ${callDefs.length}` }}>
                    <span className="rounded-full bg-down px-2 py-0.5 text-[11px] font-bold text-white">WTT {fmtPill(chain.analytics?.wtt)}</span>
                  </div>
                  <div className="sticky left-0 right-0 z-10 flex justify-center px-1.5">
                    <span className="num rounded-md bg-strike px-2 py-0.5 text-[12px] font-bold text-black">
                      {chain.basis === "future" ? "FUT" : "SPOT"} {spot?.toFixed(2)}
                    </span>
                  </div>
                  <div className="relative flex items-center justify-end px-2" style={{ gridColumn: `span ${putDefs.length}` }}>
                    <span className="rounded-full bg-down px-2 py-0.5 text-[11px] font-bold text-white">WTB {fmtPill(chain.analytics?.wtb)}</span>
                  </div>
                </div>
              );
            }
            return (
              <ChainRow key={it.row.strike} style={style} template={template} row={it.row} rowIndex={it.index} chain={chain} callDefs={callDefs} putDefs={putDefs}
                stats={stats} levels={levels} hl={hl} flash={flash} flashSeq={flashSeq} onStrike={onStrike} ctxOf={ctxOf} grouping={grouping}
                colorMax={p.colorMax} colorNear={p.colorNear} />
            );
          })}
        </div>
      </div>
      {/* totals: stick to the bottom of the screen (above the mobile tab bar) */}
      <div ref={footRef} className="sticky bottom-[var(--tabbar,60px)] z-20 overflow-hidden rounded-b-[14px] md:bottom-0">
        <div className="grid border-t-2 border-line bg-raised text-[14px] font-semibold" style={{ gridTemplateColumns: template, ...fill }} role="row" aria-label="Totals">
          {callDefs.map((d) => <div key={`fc-${d.id}`} className="px-2 py-3 text-right">{footCell("ce", d)}</div>)}
          <div className="sticky left-0 right-0 z-10 bg-raised px-1 py-1.5 text-center">
            <div className="text-[10px] font-bold uppercase tracking-wide text-muted">PE-CE OI Chg</div>
            <div className={`num text-[14px] font-bold ${net !== null && net > 0 ? "text-up" : net !== null && net < 0 ? "text-down" : ""}`}>{fmtNum(net, 0, grouping)}</div>
            {greekChg && ow && (
              <div className="num text-[10px] text-muted" title="OI-weighted change totals (PE − CE)">
                Vega {compactSigned(ow.net?.vega)} · Theta {compactSigned(ow.net?.theta)}
              </div>
            )}
          </div>
          {putDefs.map((d) => <div key={`fp-${d.id}`} className="px-2 py-3 text-left">{footCell("pe", d)}</div>)}
        </div>
      </div>
    </div>
  );
}

function compactSigned(v: number | null | undefined) {
  if (v === null || v === undefined) return "—";
  const a = Math.abs(v);
  const s = v > 0 ? "+" : v < 0 ? "-" : "";
  return a >= 1e7 ? `${s}${(a / 1e7).toFixed(2)}Cr` : a >= 1e5 ? `${s}${(a / 1e5).toFixed(2)}L` : `${s}${a.toFixed(0)}`;
}

interface RowProps {
  style: React.CSSProperties; template: string; row: Row; rowIndex: number; chain: Chain; callDefs: ColDef[]; putDefs: ColDef[];
  stats: Record<string, ColumnStats>; levels: Levels; hl: { enabled: boolean; maxOn: boolean; nearOn: boolean; threshold: number };
  flash: Map<string, number>; flashSeq: number; onStrike: (k: number) => void; ctxOf: (k: number, s: "ce" | "pe") => Ctx;
  grouping: "indian" | "intl"; colorMax: string; colorNear: string;
}

export const WEAK_COLOR = "#E8A200";        // "darkest yellow": the WTT / WTB strike

/** OI / Volume cells follow the support-resistance rules; other columns use plain column-max rules. */
function levelMark(l: Level | null, strike: number, v: number, hl: RowProps["hl"]): { m: "max" | "weak" | "near" | null; pom: number | null; tag: string } {
  if (!l || !l.max) return { m: null, pom: null, tag: "" };
  const pom = (Math.abs(v) / l.max) * 100;
  if (!hl.enabled) return { m: null, pom, tag: "" };
  if (hl.maxOn && strike === l.strike) return { m: "max", pom: 100, tag: l.side === "ce" ? "RES" : "SUP" };
  if (hl.nearOn && strike === l.weakStrike) return { m: "weak", pom, tag: l.type === "wtt" ? "WTT" : "WTB" };
  if (hl.nearOn && l.range.has(strike) && pom >= hl.threshold) return { m: "near", pom, tag: "" };
  return { m: null, pom, tag: "" };
}

const ChainRow = memo(function ChainRow({ style, template, row, rowIndex, chain, callDefs, putDefs, stats, levels, hl, flash, flashSeq,
  onStrike, ctxOf, grouping, colorMax, colorNear }: RowProps) {
  const spot = chain.basis_price;
  const atm = chain.atm === row.strike;
  const itm = { ce: spot !== null && row.strike < spot, pe: spot !== null && row.strike > spot };
  const cell = (side: "ce" | "pe", d: ColDef) => {
    const v = d.get(row[side], ctxOf(row.strike, side));
    const st = stats[`${side}|${d.id}`];
    const num = typeof v === "number" ? v : null;
    const isLevel = d.id === "oi" || d.id === "volume";
    const lv = isLevel && num !== null
      ? levelMark(side === "ce" ? levels.resistance[d.id as "oi"] : levels.support[d.id as "oi"], row.strike, num, hl) : null;
    const m = lv ? lv.m : st && num !== null ? mark(num, rowIndex, st, hl) : null;
    const pom = lv ? lv.pom : st && num !== null ? percentOfMax(num, st) : null;
    const tag = lv?.tag ?? "";
    const f = flash.get(`${row.strike}|${side}|${d.id}`);
    const bg = m === "max" ? colorMax : m === "weak" ? WEAK_COLOR : m === "near" ? colorNear : itm[side] ? "var(--itm)" : undefined;
    const fg = m === "max" ? "#fff" : m === "weak" || m === "near" ? "#1a1400" : undefined;
    let main: React.ReactNode;
    if (num === null) main = <span className="text-muted">—</span>;
    else if (d.kind === "pct") main = <span className={m ? "" : num > 0 ? "text-up" : num < 0 ? "text-down" : ""}>{fmtPct(num)}</span>;
    else {
      const txt = fmtNum(num, d.decimals, grouping);
      main = <span className={`${txt.length > 10 ? "text-[14.5px] md:text-[15px]" : ""} ${!m && d.signed ? (num > 0 ? "text-up" : num < 0 ? "text-down" : "") : ""}`}>{txt}</span>;
    }
    return (
      <div key={`${side}-${d.id}`} role="cell"
        className={`flex flex-col justify-center px-2 ${side === "ce" ? "items-end text-right" : "items-start text-left"} ${m === "max" || m === "weak" ? "font-bold" : ""}`}
        style={{ background: bg, color: fg }}>
        <span key={f ? flashSeq : "s"} className={`num text-[16px] leading-tight md:text-[17px] ${f ? (f > 0 ? "flash-up" : "flash-down") : ""}`}>{main}</span>
        {d.highlight && pom !== null && (
          <span className={`num text-[11.5px] leading-tight ${m ? "" : "text-muted"}`}>{m === "max" ? "100.00%" : `${pom.toFixed(2)}%`}{tag && <b className="ml-1 tracking-wide">{tag}</b>}</span>
        )}
      </div>
    );
  };
  return (
    <div style={{ ...style, gridTemplateColumns: template }} role="row" className={`grid border-b border-line/70 ${atm ? "bg-[var(--atm)]" : ""}`}>
      {callDefs.map((d) => cell("ce", d))}
      <button role="cell" onClick={() => onStrike(row.strike)} aria-label={`Strike ${row.strike}, open details`}
        className={`num sticky left-0 right-0 z-10 flex items-center justify-center border-x border-strike/40 text-[18px] font-bold ${atm ? "bg-strike text-black" : "bg-surface text-strike hover:bg-raised"}`}>
        {fmtNum(row.strike, row.strike % 1 ? 2 : 0, grouping)}
      </button>
      {putDefs.map((d) => cell("pe", d))}
    </div>
  );
});
