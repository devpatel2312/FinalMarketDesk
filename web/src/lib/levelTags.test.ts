import { expect, it } from "vitest";
import { findLevels, withTags } from "./levels";
import type { SRCurrent } from "./sr";
import type { Row } from "./types";

const row = (strike: number, oi: number, volume: number) => ({ strike, ce: { oi, volume }, pe: { oi: 1, volume: 1 } }) as unknown as Row;
const cols = findLevels([row(100, 10, 10), row(110, 100, 97), row(120, 90, 100), row(130, 80, 78)], 110);
const now = (x: object) => ({ state: "STRONG", origin: "BOTTOM", prev: 110, challenger: 130, pct: 78, metric: "volume", moving: false, rises: null, ...x });
const sr = (leader_metric: string, events?: object[]) => ({ support: null, resistance: { strike: 120, leader_metric, label: "VOL", events } }) as unknown as SRCurrent;
const tags = (s: SRCurrent | null, rise = 5) => { const r = withTags(cols, s, rise).resistance; return [r.oi!, r.volume!].map((l) => l.tags && [...l.tags]); };

it("tags only the card's level and its WTT / WTB strike, each in its own column", () => {
  expect(tags(sr("volume", [now({})]))).toEqual([[], [[120, "RES"]]]);                       // 110 at 97% is fading: no WTB
  expect(tags(sr("oi+vol", [now({ state: "WTT" })]))).toEqual([[[120, "RES"]], [[120, "RES"], [130, "WTT"]]]);
});
it("follows the chosen rise, and keeps the column's own tags until the level is known", () => {
  const s = sr("volume", [now({ rises: [9] }), now({ state: "WTB", challenger: 110, rises: [5] })]);
  expect([tags(s, 5)[1], tags(s, 9)[1]]).toEqual([[[120, "RES"], [110, "WTB"]], [[120, "RES"]]]);
  expect(tags(null)).toEqual([undefined, undefined]);
  expect(tags(sr("volume"))).toEqual([undefined, undefined]);
});
