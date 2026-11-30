/** Preferences (localStorage only - never market data) and connection status. */
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { DEFAULT_COLUMNS, migrateColumns } from "../components/chain/columns";

export type Theme = "system" | "dark" | "light";
export type Baseline = "open" | "prev";

/** call side, outward -> strike (CE OI Chg | CE OI | CE Volume | CE LTP | Strike | ...mirrored) */
export const DEFAULT_CALL_COLUMNS = DEFAULT_COLUMNS;
const OLD_DEFAULT = ["delta", "iv", "oi_chg", "oi", "volume"];

export interface ColumnPreset { id: string; name: string; columns: string[] }

export interface Prefs {
  theme: Theme;
  threshold: number;
  highlightOn: boolean;
  maxOn: boolean;
  nearOn: boolean;
  colorMax: string;
  colorNear: string;
  columns: string[];               // call side, left -> strike; put side mirrors it
  columnPresets: ColumnPreset[];   // named presets saved from the Columns panel
  baseline: Baseline;
  basis: "spot" | "future";
  tz: string;
  strikesAround: number;           // 0 = all strikes
  dockCollapsed: boolean;
  chartPalette: "classic" | "mono";
  set: (p: Partial<Prefs>) => void;
}

export const usePrefs = create<Prefs>()(
  persist(
    (set) => ({
      theme: "system", threshold: 75, highlightOn: true, maxOn: true, nearOn: true,
      colorMax: "#3B7BFF", colorNear: "#FFD23F", columns: DEFAULT_CALL_COLUMNS, columnPresets: [], baseline: "open",
      basis: "spot", tz: "Asia/Kolkata", strikesAround: 0, dockCollapsed: false, chartPalette: "classic",
      set: (p) => set(p),
    }),
    {
      name: "prefs", version: 3,
      // v2: S-Reversal column removed. v3 (TASK 5): column registry from fields.json - d_* ids become
      // dopen_* / dprev_* (they followed the baseline setting), the untouched old default becomes the new one.
      migrate: (state: any) => {
        const cols: string[] = state?.columns ?? DEFAULT_CALL_COLUMNS;
        const same = cols.length === OLD_DEFAULT.length && cols.every((c, i) => c === OLD_DEFAULT[i]);
        return { ...state, columnPresets: state?.columnPresets ?? [],
          columns: same ? DEFAULT_CALL_COLUMNS : migrateColumns(cols, state?.baseline === "prev" ? "prev" : "open") };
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
