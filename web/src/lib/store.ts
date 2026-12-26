/** Preferences (localStorage only - never market data) and connection status. */
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { type AlgoPlan, type AlgoRules, withStarts } from "./algo";
import type { ShownLines } from "../orderflow/srLines";
import { addCalculated, DEFAULT_COLUMNS, migrateColumns } from "../components/chain/columns";

export type Theme = "system" | "dark" | "light";

/** call side, outward -> strike; default is CE Volume | CE OI | CE LTP | Strike | mirrored puts */
export const DEFAULT_CALL_COLUMNS = DEFAULT_COLUMNS;
const OLD_DEFAULTS = [
  ["delta", "iv", "oi_chg", "oi", "volume"],
  ["oi", "volume", "iv", "ltp"],
];

export interface ColumnPreset { id: string; name: string; columns: string[] }

export interface Prefs {
  theme: Theme;
  threshold: number;
  highlightOn: boolean;
  maxOn: boolean;
  nearOn: boolean;
  highlightColumns: string[];
  colorMax: string;
  colorNear: string;
  columns: string[];               // call side, left -> strike; put side mirrors it
  columnPresets: ColumnPreset[];   // named presets saved from the Columns panel
  basis: "spot" | "future";
  tz: string;
  strikesAround: number;           // 0 = all strikes
  weaknessBase: number;            // % taken off the WTT / WTB % for the expected top / bottom lines
  srRise: number;                  // S/R events: points the previous strike must rise again before it counts (1-20)
  /** algo settings of the testing page (components/AlgoSettings.tsx) */
  algoRules: Partial<AlgoRules>;                       // for instruments without own rules: those saved while all shared one set
  algoRulesOf: Record<string, Partial<AlgoRules>>;     // per instrument
  algoPoints: Record<string, Partial<AlgoPlan>>;       // per instrument
  algoSetups: Record<string, { rules: AlgoRules; plan: AlgoPlan }>;   // named setups of all the logics, for any instrument
  chartLines: Partial<ShownLines>; // lines of the order-flow chart that are on / off
  deltaDays: number;               // custom delta boxes: how many past days are drawn
  dockCollapsed: boolean;
  chartPalette: "classic" | "mono";
  set: (p: Partial<Prefs>) => void;
}

export const usePrefs = create<Prefs>()(
    persist(
    (set) => ({
      theme: "system", threshold: 75, highlightOn: true, maxOn: true, nearOn: true, highlightColumns: ["volume", "oi"],
      colorMax: "#3B7BFF", colorNear: "#FFD23F", columns: DEFAULT_CALL_COLUMNS, columnPresets: [],
      basis: "spot", tz: "Asia/Kolkata", strikesAround: 0, weaknessBase: 40, srRise: 5, algoRules: {}, algoSetups: {}, ...withStarts({}), chartLines: {}, deltaDays: 5, dockCollapsed: false, chartPalette: "classic",
      set: (p) => set(p),
    }),
    {
      name: "prefs", version: 20,
      // v5: reduce the built-in Default preset to Volume, OI and LTP. Preserve custom selections.
      // v6: Delta Wtd OI and Custom Delta are added once to saved columns (they can be removed again).
      // v7: Bull Run and Blood Bath end a direction of the algo for the day; an empty list saved before that is dropped once.
      // v8, v9: the starting setups of NIFTY, SENSEX and BANKNIFTY are put in once (they can be changed again).
      migrate: (state: any, version: number) => {
        if (version < 7 && state?.algoRules?.never_today?.length === 0) delete state.algoRules.never_today;
        for (const r of [state?.algoRules, ...Object.values(state?.algoRulesOf ?? {})] as any[]) {
          if (r && version < 10) delete r.or_stable;      // v10: on for all, with one hour
          if (r && version < 12) delete r.use_chain;      // v12: the option chain check is on for all
          if (r && version < 15) delete r.exit_on_event;  // v15: target or event turned for all, no fixed stop loss
          if (r && version < 20 && typeof r.check === "string") { r.checks = [r.check]; delete r.check; }   // v20: several checks can be ticked
        }
        if (version < 15) for (const p of Object.values(state?.algoPoints ?? {}) as any[]) if (p) p.stop_points = p.stop_pct = 0;
        for (const s of ["NIFTY", "SENSEX", "BANKNIFTY"]) if (version < 14 && state?.algoRulesOf?.[s]) state.algoRulesOf[s].oi_shift = "off";      // v14: v13 had put it on
        for (const s of ["NIFTY", "BANKNIFTY"]) if (version < 11 && state?.algoRulesOf?.[s]) state.algoRulesOf[s].never_today = [];      // v11: no whole-day stop for these two
        const cols: string[] = state?.columns ?? DEFAULT_CALL_COLUMNS;
        const same = OLD_DEFAULTS.some((old) => cols.length === old.length && cols.every((c, i) => c === old[i]));
        const { baseline: _b, ...rest } = state ?? {};
        if (version < 19 && state?.chartLines) delete state.chartLines.delta;     // v19: the delta boxes are off at first
        if (version < 18 && state?.algoRulesOf?.NIFTY) Object.assign(state.algoRulesOf.NIFTY, { use_game: true, game_stop: "strong" });   // v18: game of % on for NIFTY
        // v16 (chart of accuracy, taken back in v17) dropped the event rules: the starting setups of the three indices come back once
        return { ...rest, ...(version < 9 || version === 16 ? withStarts(rest) : {}), columnPresets: state?.columnPresets ?? [],
          columns: version >= 6 ? cols : same ? DEFAULT_CALL_COLUMNS : addCalculated(migrateColumns(cols)) };
      },
    },
  ),
);

export function applyTheme(t: Theme) {
  const dark = t === "dark" || (t === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", dark ? "#070B14" : "#F4F6FB");
}

/** Full option-chain view: hides the app chrome (dock, mobile tabs). Not persisted. */
export interface View { full: boolean; setFull: (full: boolean) => void }
export const useView = create<View>((set) => ({ full: false, setFull: (full) => set({ full }) }));

export interface Conn { state: "connecting" | "open" | "reconnecting"; polling: boolean; lastMsg: number; set: (c: Partial<Conn>) => void }
export const useConn = create<Conn>((set) => ({ state: "connecting", polling: false, lastMsg: 0, set: (c) => set(c) }));
