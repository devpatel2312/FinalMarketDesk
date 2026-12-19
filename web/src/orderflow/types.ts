// Wire types for /api/orderflow (docs/WS_PROTOCOL.md)

/** [price, res_dq, sup_dq, res_qty, sup_qty, res_orders, sup_orders] - bucket lower edge first */
export type LadderRow = [number, number, number, number, number, number, number];

export interface FpCell {
  bear: number; bull: number; bear_qty: number; bull_qty: number; trades: number; unknown: number;
  ask_orders: number; bid_orders: number; cancel_qty: number; cancel_dq: number; imb: "bull" | "bear" | null;
  ce?: { bull: number; bear: number }; pe?: { bull: number; bear: number };
  val?: { bull: number; bear: number } | null;  // traded premium value in Rs; null / absent = not recorded
  top?: [string, number][];                     // ["YYYY-MM-DD strike CE|PE", lots x |delta|] - top contributors
}

export interface FpCandle {
  t: number; tf: string; status: "captured";
  o: number | null; h: number | null; l: number | null; c: number | null;
  volume: number; delta: number; poc: number | null;
  cells: Record<string, FpCell>; backfilled?: boolean;
}

export type CandleStatus = "captured" | "no_orderflow";

export interface ChartCandle {
  t: number; o: number; h: number; l: number; c: number; v?: number | null;
  status: CandleStatus; volume?: number; delta?: number; poc?: number | null;
  cells?: Record<string, FpCell>; backfilled?: boolean;
}

/** Newest session (backfill + live) in lots x |delta|, and the traded premium in Rs. */
export interface DayTotals { date: string; buy: number; sell: number; delta: number; buy_val: number; sell_val: number }

export interface Stats {
  underlying: string; spot: number | null; bucket: number | null;
  forwards: Record<string, { F: number; method: string; basis: number }>;
  support_dq: number; resistance_dq: number; day?: DayTotals | null; chg?: number | null; chg_pct?: number | null; mapping_mode: "implied" | "strike";
  quantity_unit?: "lots" | "units";
}

export interface Status {
  type: "status"; state: string; snapshot_ts: number | null; connected?: boolean; feed_last_ms?: number | null;
  latency_ms?: number | null; msg_rate?: number; subscriptions?: number; errors?: string[]; mode?: string;
  backfill?: { state: "running" | "done" | "error"; done: number; total: number; seq: number; error: string | null } | null;
}

export interface ExpiryScore {
  expiry: string; score: number; vol_share: number; oi_share: number; doi_share: number; event_bonus: number;
  events: string[]; reasons: string[]; selected: boolean; pinned: boolean; excluded: boolean;
}

export interface Selection {
  underlying?: string; selected: string[]; nearest?: string | null; monthly?: string | null;
  computed_at_ms?: number; scores?: ExpiryScore[];
  choice?: string; strikes?: number | "all"; expiries?: string[];      // feed choice and every listed expiry
}

/** expiry: "current" | "smart" | "YYYY-MM-DD"; strikes: N above and N below ATM, or "all". */
export interface FeedChoice { expiry: string; strikes: number | "all" }
export interface FeedPrefs { default: FeedChoice; symbols: Record<string, Partial<FeedChoice>> }

/** Candle profile (docs/SPEC.md "CANDLE PROFILE"). Quantities in lots; money in Rs. */
export interface ProfileSection {
  volume: { lots: number; dq: number; trades: number };
  ask: { lots: number; dq: number; orders: number; trades: number };
  bid: { lots: number; dq: number; orders: number; trades: number };
  inside: { lots: number; dq: number; resolved: { near: number; tick: number; index: number; split: number } };
  aggression: { bull_dq: number; bear_dq: number; delta: number };
  confirmation: { agree: number; total: number; pct: number | null };
  book: { open: number[] | null; close: number[] | null; change: number[] | null; fields: string[] };
  cancelled: { ask_lots: number; bid_lots: number };
  oi: { start: number | null; end: number | null; change_lots: number; change_dq: number; change_dw?: number; opening: number; closing: number;
    transfer: number; unallocated: number; buildup: string | null; buildup_counts: Record<string, number> };
  money: { bull: number; bear: number; net: number; bull_raw: number; bear_raw: number; bull_share_pct: number | null;
    added: number; released: number; passive_bull: number; passive_bear: number; margin_estimated_lots: number;
    bull_added?: number; bull_released?: number; bear_added?: number; bear_released?: number };
  pnl: { bull: number; bear: number };
}
export interface ProfileNowSection { bid_lots: number; bid_orders: number; ask_lots: number; ask_orders: number; oi_lots: number }
export type ProfileNow = Record<"CE" | "PE" | "TOTAL", ProfileNowSection>;

export interface CandleProfile {
  t: number; tf: string; underlying: string;
  price: { o: number | null; h: number | null; l: number | null; c: number | null; vwap: number | null; forwards: Record<string, number> };
  CE: ProfileSection; PE: ProfileSection; TOTAL: ProfileSection;
  delta: number; cum_delta?: number; poc: number | null; trade_count_approx: boolean;
  verdict: { label: string; move: number; aggressor?: string; absorbed_at?: number | null; absorbed_by?: string };
  top_bull: { expiry: string; strike: number; type: string; flow: number }[];
  top_bear: { expiry: string; strike: number; type: string; flow: number }[];
}

export interface Snapshot {
  type: "snapshot"; symbol: string; market: string; mode: string; state: string; snapshot_ts: number | null;
  t: number; tf: string; bucket: number | null; filter: string[] | null; selection: Selection;
  ladder: LadderRow[]; stats: Stats; footprint: FpCandle[]; status: Status; profile?: CandleProfile[]; profile_now?: ProfileNow;
}

export interface Diff {
  type: "diff"; t: number;
  ladder?: { u: LadderRow[]; d: number[] };
  fp?: FpCandle[];
  stats?: Stats;
  profile?: CandleProfile[];
  profile_now?: ProfileNow;
}

export type ServerMsg = Snapshot | Diff | Status | { type: "selection"; selection: Selection }
  | { type: "pong"; t: number; server_t: number } | { type: "error"; error: string };

export interface BreakdownRow {
  expiry: string; strike: number; type: "CE" | "PE"; book: "bid" | "ask"; side: "RESISTANCE" | "SUPPORT";
  price: number; qty: number; lots: number | null; orders: number | null; dq: number; implied: number; delta: number; iv: number;
}

export interface OfConfig {
  ui: {
    push_max_per_sec: number; ladder_flash_ms: number; ladder_fade_ms: number;
    footprint_min_cell_px: number; footprint_min_text_px: number; theme: "dark" | "light";
    colors: { resistance: string; support: string; bearish: string; bullish: string; imbalance_outline: string;
      no_data_marker: string };
  };
  timeframes: string[]; chart_timeframes?: string[]; buckets: Record<string, number | "auto">; mapping_mode: "implied" | "strike";
  footprint_price_source: string; imbalance_ratio: number; favourites: string[]; max_expiries: number;
}
