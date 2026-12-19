// Order-flow chart state, outside React. WS messages are applied into Maps; the render loop
// reads version counters to see what changed, so nothing re-renders per message.
import { BookLevels } from "./bookLevels";
import type { CandleProfile, ChartCandle, Diff, FpCandle, LadderRow, ProfileNow, Selection, Snapshot, Stats, Status } from "./types";

export interface Fading { row: LadderRow; at: number }

export class OrderFlowState {
  ladder = new Map<number, LadderRow>();
  flashAt = new Map<number, number>();      // bucket -> time it last changed (flash)
  fading = new Map<number, Fading>();       // removed buckets fading out
  candles: ChartCandle[] = [];              // chart candles (REST history + live), ascending
  private index = new Map<number, number>(); // candle t -> index in `candles`
  stats: Stats | null = null;
  status: Status | null = null;
  selection: Selection | null = null;
  profiles = new Map<number, CandleProfile>(); // candle start -> profile (client tf / expiry filter)
  profileV = 0;
  profileNow: ProfileNow | null = null;     // resting book + OI now (also the market-closed snapshot)
  readonly book = new BookLevels();         // largest resistance / support of the ladder around the price
  bucket: number | null = null;
  state = "CONNECTING";
  snapshotTs: number | null = null;
  // versions: bumped on change, read by the render loop
  ladderV = 0;
  fpV = 0;
  candlesV = 0;        // whole-series change (setData)
  lastCandleV = 0;     // only the newest candle changed (series.update)
  summaryV = 0;        // stats / status / selection (React top bar)
  constructor(public flashMs = 400, public fadeMs = 1500) {}

  // ------------------------------------------------------------------------------- candles
  setCandles(cs: ChartCandle[]): void {
    this.candles = [...cs].sort((a, b) => a.t - b.t);
    this.index = new Map(this.candles.map((c, i) => [c.t, i]));
    this.candlesV++;
    this.fpV++;
  }

  /** Merge a live footprint candle (cells + OHLC from captured ticks). */
  mergeFp(fp: FpCandle): "update" | "append" | "insert" | "cells" | "skip" {
    const i = this.index.get(fp.t);
    if (i !== undefined) {
      const c = this.candles[i];
      c.cells = fp.cells; c.volume = fp.volume; c.delta = fp.delta; c.poc = fp.poc; c.backfilled = fp.backfilled;
      c.status = Object.keys(fp.cells).length ? fp.status : c.status;
      const before = c.h + c.l * 7 + c.c * 13;
      if (fp.h !== null && fp.l !== null && fp.c !== null) {
        c.h = Math.max(c.h, fp.h); c.l = Math.min(c.l, fp.l); c.c = fp.c;
      }
      if (c.h + c.l * 7 + c.c * 13 === before) return "cells";      // overlay-only change: no series update
      return i === this.candles.length - 1 ? "update" : "insert";
    }
    if (fp.o === null || fp.h === null || fp.l === null || fp.c === null) return "skip";
    const nc: ChartCandle = { t: fp.t, o: fp.o, h: fp.h, l: fp.l, c: fp.c, status: Object.keys(fp.cells).length ? fp.status : "no_orderflow",
      volume: fp.volume, delta: fp.delta, poc: fp.poc, cells: fp.cells, backfilled: fp.backfilled };
    const last = this.candles[this.candles.length - 1];
    if (!last || fp.t > last.t) {
      this.candles.push(nc);
      this.index.set(fp.t, this.candles.length - 1);
      return "append";
    }
    this.setCandles([...this.candles, nc]);
    return "insert";
  }

  private applyFp(list: FpCandle[] | undefined): void {
    if (!list?.length) return;
    let whole = false, last = false;
    for (const fp of list) {
      const r = this.mergeFp(fp);
      if (r === "insert") whole = true;
      if (r === "update" || r === "append") last = true;
      if (r !== "skip") this.fpV++;
    }
    if (whole) this.candlesV++; else if (last) this.lastCandleV++;
  }

  // -------------------------------------------------------------------------------- ladder
  private setRow(r: LadderRow, now: number): void {
    const old = this.ladder.get(r[0]);
    if (!old || old[1] !== r[1] || old[2] !== r[2]) this.flashAt.set(r[0], now);
    this.ladder.set(r[0], r);
    this.fading.delete(r[0]);
  }

  private removeRow(price: number, now: number): void {
    const old = this.ladder.get(price);
    if (old) this.fading.set(price, { row: old, at: now });
    this.ladder.delete(price);
    this.flashAt.delete(price);
  }

  /** True while flashes or fades are animating (the render loop keeps redrawing). */
  animating(now: number): boolean {
    for (const t of this.flashAt.values()) if (now - t < this.flashMs) return true;
    for (const [p, f] of this.fading) {
      if (now - f.at < this.fadeMs) return true;
      this.fading.delete(p);
    }
    return false;
  }

  // ---------------------------------------------------------------------------- messages
  applySnapshot(m: Snapshot, now = performance.now()): void {
    this.ladder.clear(); this.flashAt.clear(); this.fading.clear();
    for (const r of m.ladder) this.ladder.set(r[0], r);
    this.bucket = m.bucket;
    this.stats = m.stats;
    this.status = m.status;
    this.selection = m.selection;
    this.state = m.state;
    this.snapshotTs = m.snapshot_ts;
    this.applyFp(m.footprint);
    this.profiles.clear();
    this.applyProfiles(m.profile);
    if (m.profile_now) { this.profileNow = m.profile_now; this.profileV++; }
    this.ladderV++; this.summaryV++;
    this.book.reset();
    this.book.update(this.ladder, this.stats?.spot, this.bucket, now);
  }

  applyDiff(m: Diff, now = performance.now()): void {
    if (m.ladder) {
      for (const r of m.ladder.u) this.setRow(r, now);
      for (const p of m.ladder.d) this.removeRow(p, now);
      this.ladderV++;
    }
    this.applyFp(m.fp);
    this.applyProfiles(m.profile);
    if (m.profile_now) { this.profileNow = m.profile_now; this.profileV++; }
    if (m.stats) { this.stats = m.stats; if (m.stats.bucket) this.bucket = m.stats.bucket; this.summaryV++; }
    if (m.ladder || m.stats) this.book.update(this.ladder, this.stats?.spot, this.bucket, now);
  }

  /** Historical view: everything shown at one moment of the past. */
  applyReplay(candles: ChartCandle[], profiles: CandleProfile[], stats: Stats, bucket: number | null): void {
    this.bucket = bucket;
    this.stats = stats;
    this.state = "REPLAY";
    this.profiles = new Map(profiles.map((p) => [p.t, p]));
    this.profileV++; this.summaryV++;
    this.setCandles(candles);
  }

  applyProfiles(list: CandleProfile[] | undefined): void {
    if (!list?.length) return;
    for (const p of list) this.profiles.set(p.t, p);
    this.profileV++;
  }

  applyStatus(m: Status): void {
    this.status = m;
    if (m.state && !m.state.startsWith("REPLAY_")) this.state = m.state;
    this.snapshotTs = m.snapshot_ts ?? this.snapshotTs;
    this.summaryV++;
  }

  applySelection(sel: Selection): void { this.selection = sel; this.summaryV++; }

  // ------------------------------------------------------------------------------ queries
  /** Visible max of res/sup dq for bar scaling (only rows in [lo, hi]). */
  ladderMax(lo: number, hi: number): number {
    let m = 0;
    for (const r of this.ladder.values()) if (r[0] >= lo && r[0] <= hi) m = Math.max(m, r[1], r[2]);
    return m;
  }

  candleAt(i: number): ChartCandle | undefined { return this.candles[i]; }
}

/** Candles the chart series still needs when it already holds the first `drawn`: the last drawn one (it may have
 *  changed before it closed) and everything after it. Several can be waiting, because the browser pauses the render
 *  loop while the tab is hidden. */
export const pendingCandles = (candles: ChartCandle[], drawn: number): ChartCandle[] => candles.slice(Math.max(0, drawn - 1));

/** 1234 -> "1.2k", 2_500_000 -> "2.5M" (cell/bar labels). */
export function compact(v: number): string {
  const a = Math.abs(v);
  if (a >= 1e9) return `${(v / 1e9).toFixed(a >= 1e10 ? 0 : 1)}B`;
  if (a >= 1e6) return `${(v / 1e6).toFixed(a >= 1e7 ? 0 : 1)}M`;
  if (a >= 1e3) return `${(v / 1e3).toFixed(a >= 1e4 ? 0 : 1)}k`;
  if (a >= 10) return v.toFixed(0);
  if (a >= 1) return v.toFixed(1);
  return a === 0 ? "0" : v.toFixed(2);
}
