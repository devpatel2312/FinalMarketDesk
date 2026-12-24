/** Preferences (localStorage only - never market data) and connection status. */
import { create } from "zustand";
import { persist } from "zustand/middleware";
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
      basis: "spot", tz: "Asia/Kolkata", strikesAround: 0, weaknessBase: 40, srRise: 5, chartLines: {}, deltaDays: 5, dockCollapsed: false, chartPalette: "classic",
      set: (p) => set(p),
    }),
    {
      name: "prefs", version: 23,
      // v5: reduce the built-in Default preset to Volume, OI and LTP. Preserve custom selections.
      // v6: Delta Wtd OI and Custom Delta are added once to saved columns (they can be removed again).
      migrate: (state: any, version: number) => {
        const cols: string[] = state?.columns ?? DEFAULT_CALL_COLUMNS;
        const same = OLD_DEFAULTS.some((old) => cols.length === old.length && cols.every((c, i) => c === old[i]));
        const { baseline: _b, ...rest } = state ?? {};
        if (version < 19 && state?.chartLines) delete state.chartLines.delta;     // v19: the delta boxes are off at first
        return { ...rest, columnPresets: state?.columnPresets ?? [],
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
