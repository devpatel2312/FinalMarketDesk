// Updated by Codex
import { useWindowVirtualizer } from "@tanstack/react-virtual";
import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { fmtPill } from "../../lib/analytics";
import { indian } from "../../lib/format";
import { type ColumnStats, columnStats, mark, percentOfMax } from "../../lib/highlight";
import { usePrefs } from "../../lib/store";
import { findLevels, type Level, type Levels } from "../../lib/levels";
import { AGG_LABEL, aggregate } from "../../lib/totals";
import type { Chain, Row } from "../../lib/types";
import { type ColDef, colDef, type Ctx, formatValue, GREEK_CHANGE } from "./columns";

const CELL_W = 122;
const STRIKE_W = 128;
const ROW_H = 56;
const VIRT_COLS_FROM = 20;       // column virtualisation kicks in above this many cells per row
const COL_OVERSCAN = 3;

/** Which call / put cells are inside (or near) the horizontal viewport. All of them when few. */
export interface ColRange { c0: number; c1: number; p0: number; p1: number }

export function visibleColumns(nCall: number, nPut: number, left: number, width: number, containerW: number): ColRange {
  const all = { c0: 0, c1: nCall, p0: 0, p1: nPut };
  if (nCall + nPut <= VIRT_COLS_FROM || width <= 0) return all;
  const tw = Math.max(CELL_W, (containerW - STRIKE_W) / (nCall + nPut));     // actual track width (minmax 1fr)
  const lo = left - COL_OVERSCAN * tw, hi = left + width + COL_OVERSCAN * tw;
  const c0 = Math.max(0, Math.floor(lo / tw)), c1 = Math.min(nCall, Math.ceil(hi / tw));
  const px = nCall * tw + STRIKE_W;                                           // x where the put cells start
  const p0 = Math.max(0, Math.floor((lo - px) / tw)), p1 = Math.min(nPut, Math.ceil((hi - px) / tw));
  return { c0: Math.min(c0, nCall), c1: Math.max(c1, 0), p0: Math.min(p0, nPut), p1: Math.max(p1, 0) };
}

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
  onSR?: (side: "S" | "R") => void;   // the S/R chips in OI/Volume cells open the S/R history drawer
  centerKey?: string;            // change it to re-centre the spot line (e.g. entering / leaving full view)
}

type Item = { type: "row"; row: Row; index: number } | { type: "spot" };

export function fmtNum(v: number | null, decimals: number, grouping: "indian" | "intl") {
  if (v === null || v === undefined) return "—";
  return grouping === "indian" ? indian(v, decimals)
    : v.toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
}

export function ChainTable({ chain, rows, columns, flash, flashSeq, onStrike, grouping = "indian", showDivider = true, stickyTop = 0, centerKey = "", onSR }: Props) {
  const p = usePrefs();
  const defs = columns.map(colDef).filter(Boolean) as ColDef[];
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
        out[`${side}|${d.id}`] = columnStats(rows.map((r) => d.get(r[side], ctxOf(r, side))));
      }
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, columns.join(","), spot]);

  function ctxOf(row: Row, side: "ce" | "pe"): Ctx {
    return { strike: row.strike, side, row, basis: spot, analytics: chain.analytics };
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
  // horizontal viewport (column virtualisation): updated once per frame while scrolling / resizing
  const [hview, setHview] = useState({ left: 0, width: 0 });
  const hraf = useRef(0);
  const readX = () => {
    const el = bodyRef.current;
    if (!el || hraf.current) return;
    hraf.current = requestAnimationFrame(() => {
      hraf.current = 0;
      setHview((v) => (v.left === el.scrollLeft && v.width === el.clientWidth ? v : { left: el.scrollLeft, width: el.clientWidth }));
    });
  };
  useLayoutEffect(() => {
    const el = bodyRef.current;
    if (!el) return;
    setHview({ left: el.scrollLeft, width: el.clientWidth });
    const ro = new ResizeObserver(readX);
    ro.observe(el);
    return () => { ro.disconnect(); cancelAnimationFrame(hraf.current); hraf.current = 0; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const syncX = () => {
    const x = bodyRef.current?.scrollLeft ?? 0;
    if (headRef.current) headRef.current.scrollLeft = x;
    if (footRef.current) footRef.current.scrollLeft = x;
    readX();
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
  const owBase = defs.some((d) => d.id.startsWith("dprev_")) && !defs.some((d) => d.id.startsWith("dopen_")) ? "prev" : "open";
  const ow = chain.oi_weighted?.[owBase];

  const nC = callDefs.length, nP = putDefs.length;
  const range = useMemo(() => visibleColumns(nC, nP, hview.left, hview.width, hview.width), [nC, nP, hview.left, hview.width]);
  const shownCall = callDefs.map((d, i) => [d, i] as const).filter(([, i]) => i >= range.c0 && i < range.c1);
  const shownPut = putDefs.map((d, i) => [d, i] as const).filter(([, i]) => i >= range.p0 && i < range.p1);
  const gc = (side: "ce" | "pe", i: number) => ({ gridColumn: side === "ce" ? i + 1 : nC + 2 + i });
  const strikeCol = { gridColumn: nC + 1 };

  const head = (
    <div className="grid border-b border-line bg-raised text-[13px] font-semibold" style={{ gridTemplateColumns: template, ...fill }} data-testid="chain-head">
      {shownCall.map(([d, i]) => <div key={`hc-${d.id}`} style={gc("ce", i)} className="truncate px-2 py-2.5 text-right text-up/90" title={d.hint ?? d.label} data-col={d.id}>{d.label}</div>)}
      <div style={strikeCol} className="strike-grad sticky left-0 right-0 z-10 px-2 py-2.5 text-center text-[13px] font-bold">STRIKE</div>
      {shownPut.map(([d, i]) => <div key={`hp-${d.id}`} style={gc("pe", i)} className="truncate px-2 py-2.5 text-left text-down/90" title={d.hint ?? d.label} data-col={d.id}>{d.label}</div>)}
    </div>
  );

  const footCell = (side: "ce" | "pe", d: ColDef) => {
    if (!d.agg) return <span className="text-muted" title="Identifiers are not totalled">—</span>;
    const v = aggregate(rows.map((r) => d.get(r[side], ctxOf(r, side))), d.agg);
    return (
      <span className={`num ${d.signed && v ? (v > 0 ? "text-up" : "text-down") : ""}`} data-testid="foot-cell" data-agg={d.agg}>
        {formatValue(d, v, grouping)}
        {AGG_LABEL[d.agg] && <span className="ml-1 text-[10px] font-semibold text-muted">{AGG_LABEL[d.agg]}</span>}
      </span>
    );
  };
  const net = chain.totals?.pe_ce_oi_chg ?? null;

  return (
    <div className="panel" role="table" aria-label="Option chain" aria-rowcount={rows.length}>
      {/* column header: sticks to the top of the page, under the top bar */}
      <div ref={headRef} className="sticky z-20 overflow-hidden rounded-t-[14px]" style={{ top: stickyTop }}>{head}</div>
      <div ref={bodyRef} onScroll={syncX} className="overflow-x-auto overflow-y-hidden" data-testid="chain-body">
        <div style={{ ...fill, height: virt.getTotalSize(), position: "relative" }}>
          {virt.getVirtualItems().map((vi) => {
            const it = items[vi.index];
            const style = { position: "absolute" as const, top: 0, left: 0, ...fill, transform: `translateY(${vi.start - margin}px)`, height: vi.size };
            if (it.type === "spot") {
              return (
                <div key="spot" role="row" aria-label={`Spot ${spot}`} style={{ ...style, gridTemplateColumns: template }} className="relative grid items-center">
                  <div aria-hidden className="pointer-events-none absolute inset-x-0 top-1/2 h-[2px] -translate-y-1/2 bg-down" />
                  {callDefs.length > 1 && <div aria-hidden style={{ gridColumn: `1 / span ${callDefs.length - 1}` }} />}
                  <div className="relative flex items-center justify-end px-1" style={{ gridColumn: callDefs.length }}>
                    <span className="rounded-full bg-down px-2 py-0.5 text-[11px] font-bold text-white">WTT {fmtPill(chain.analytics?.wtt)}</span>
                  </div>
                  <div style={strikeCol} className="sticky left-0 right-0 z-10 flex justify-center px-1.5">
                    <span className="num rounded-md bg-strike px-2 py-0.5 text-[12px] font-bold text-black">
                      {chain.basis === "future" ? "FUT" : "SPOT"} {spot?.toFixed(2)}
                    </span>
                  </div>
                  <div className="relative flex items-center px-1" style={{ gridColumn: callDefs.length + 2 }}>
                    <span className="rounded-full bg-down px-2 py-0.5 text-[11px] font-bold text-white">WTB {fmtPill(chain.analytics?.wtb)}</span>
                  </div>
                  {putDefs.length > 1 && <div aria-hidden style={{ gridColumn: `${callDefs.length + 3} / span ${putDefs.length - 1}` }} />}
                </div>
              );
            }
            return (
              <ChainRow key={it.row.strike} style={style} template={template} row={it.row} rowIndex={it.index} chain={chain} callDefs={callDefs} putDefs={putDefs} range={range}
                stats={stats} levels={levels} hl={hl} onSR={onSR} flash={flash} flashSeq={flashSeq} onStrike={onStrike} ctxOf={ctxOf} grouping={grouping}
                colorMax={p.colorMax} colorNear={p.colorNear} />
            );
          })}
        </div>
      </div>
      {/* totals: stick to the bottom of the screen (above the mobile tab bar) */}
      <div ref={footRef} className="sticky bottom-[var(--tabbar,60px)] z-20 overflow-hidden rounded-b-[14px] md:bottom-0">
        <div className="grid border-t-2 border-line bg-raised text-[14px] font-semibold" style={{ gridTemplateColumns: template, ...fill }} role="row" aria-label="Totals">
          {shownCall.map(([d, i]) => <div key={`fc-${d.id}`} style={gc("ce", i)} className="px-2 py-3 text-right">{footCell("ce", d)}</div>)}
          <div style={strikeCol} className="sticky left-0 right-0 z-10 bg-raised px-1 py-1.5 text-center">
            <div className="text-[10px] font-bold uppercase tracking-wide text-muted">PE-CE OI Chg</div>
            <div className={`num text-[14px] font-bold ${net !== null && net > 0 ? "text-up" : net !== null && net < 0 ? "text-down" : ""}`}>{fmtNum(net, 0, grouping)}</div>
            {greekChg && ow && (
              <div className="num text-[10px] text-muted" title="OI-weighted change totals (PE − CE)">
                Vega {compactSigned(ow.net?.vega)} · Theta {compactSigned(ow.net?.theta)}
              </div>
            )}
          </div>
          {shownPut.map(([d, i]) => <div key={`fp-${d.id}`} style={gc("pe", i)} className="px-2 py-3 text-left">{footCell("pe", d)}</div>)}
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
  style: React.CSSProperties; template: string; row: Row; rowIndex: number; chain: Chain; callDefs: ColDef[]; putDefs: ColDef[]; range: ColRange;
  stats: Record<string, ColumnStats>; levels: Levels; onSR?: (side: "S" | "R") => void; hl: { enabled: boolean; maxOn: boolean; nearOn: boolean; threshold: number };
  flash: Map<string, number>; flashSeq: number; onStrike: (k: number) => void; ctxOf: (r: Row, s: "ce" | "pe") => Ctx;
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

const ChainRow = memo(function ChainRow({ style, template, row, rowIndex, chain, callDefs, putDefs, range, stats, levels, onSR, hl, flash, flashSeq,
  onStrike, ctxOf, grouping, colorMax, colorNear }: RowProps) {
  const spot = chain.basis_price;
  const atm = chain.atm === row.strike;
  const itm = { ce: spot !== null && row.strike < spot, pe: spot !== null && row.strike > spot };
  const nC = callDefs.length;
  const cell = (side: "ce" | "pe", d: ColDef, i: number) => {
    const num = d.get(row[side], ctxOf(row, side));
    const st = stats[`${side}|${d.id}`];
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
    else {
      const txt = formatValue(d, num, grouping);
      main = <span className={`${txt.length > 10 ? "text-[14.5px] md:text-[15px]" : ""} ${!m && d.signed ? (num > 0 ? "text-up" : num < 0 ? "text-down" : "") : ""}`}>{txt}</span>;
    }
    return (
      <div key={`${side}-${d.id}`} role="cell" data-col={d.id} data-mark={m ?? ""}
        className={`flex flex-col justify-center px-2 ${side === "ce" ? "items-end text-right" : "items-start text-left"} ${m === "max" || m === "weak" ? "font-bold" : ""}`}
        style={{ background: bg, color: fg, gridColumn: side === "ce" ? i + 1 : nC + 2 + i }}>
        <span key={f ? flashSeq : "s"} className={`num text-[16px] leading-tight md:text-[17px] ${f ? (f > 0 ? "flash-up" : "flash-down") : ""}`}>{main}</span>
        {d.highlight && pom !== null && (
          <span className={`num text-[11.5px] leading-tight ${m ? "" : "text-muted"}`}>{m === "max" ? "100.00%" : `${pom.toFixed(2)}%`}{tag && (onSR
            ? <button type="button" className="ml-1 rounded px-1 font-bold tracking-wide underline decoration-dotted underline-offset-2 hover:bg-black/10 focus-visible:outline-2"
                data-testid="sr-chip" data-side={side === "ce" ? "R" : "S"}
                aria-label={`${tag}: open ${side === "ce" ? "resistance" : "support"} history`}
                onClick={(e) => { e.stopPropagation(); onSR(side === "ce" ? "R" : "S"); }}>{tag}</button>
            : <b className="ml-1 tracking-wide">{tag}</b>)}</span>
        )}
      </div>
    );
  };
  return (
    <div style={{ ...style, gridTemplateColumns: template }} role="row" className={`grid border-b border-line/70 ${atm ? "bg-[var(--atm)]" : ""}`}>
      {callDefs.map((d, i) => (i >= range.c0 && i < range.c1 ? cell("ce", d, i) : null))}
      <button role="cell" onClick={() => onStrike(row.strike)} aria-label={`Strike ${row.strike}, open details`} style={{ gridColumn: nC + 1 }}
        className={`num sticky left-0 right-0 z-10 flex items-center justify-center border-x border-strike/40 text-[18px] font-bold ${atm ? "bg-strike text-black" : "bg-surface text-strike hover:bg-raised"}`}>
        {fmtNum(row.strike, row.strike % 1 ? 2 : 0, grouping)}
      </button>
      {putDefs.map((d, i) => (i >= range.p0 && i < range.p1 ? cell("pe", d, i) : null))}
    </div>
  );
});
