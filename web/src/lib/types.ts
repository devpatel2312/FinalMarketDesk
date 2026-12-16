/** One option leg: the fields Nubra sends for the contract (see lib/fields.json), plus its instrument id. */
export interface Leg {
  id: string; ltp: number | null; volume: number | null; oi: number | null; bid: number | null; ask: number | null;
  bq: number | null; aq: number | null; iv: number | null; delta: number | null; gamma: number | null;
  theta: number | null; vega: number | null;
}

export interface Row { strike: number; ce: Leg | null; pe: Leg | null }

export interface Analytics {
  max_pain: number | null; pcr: number | null; pcr_volume: number | null;
  pcr_by_strike: { strike: number; pcr: number | null }[];
}

export interface Chain {
  symbol: string; expiry: string; spot: number | null; future: number | null; spot_id: string | null;
  future_id: string | null; basis: string; basis_price: number | null; chg?: number | null; chg_pct?: number | null; atm: number | null; lot_size: number;
  rows: Row[]; ts: number | null; data_ts?: number | null; totals: any; analytics: Analytics; expiries?: string[];
}

export interface Instrument {
  instrument_id: string; source: string; exchange: string; kind: string; underlying: string; symbol: string;
  expiry: string | null; strike: number | null; option_type: string | null; lot_size: number; depth_levels: number;
  update_style: string;
}

export interface Quote { name: string; id: string | null; ltp: number | null; prev_close: number | null; chg: number | null; chg_pct: number | null }
