import { describe, expect, it } from "vitest";
import { eventChallenger, eventName, metricValue, tableRows } from "../components/sr/SRDrawer";
import type { SREvent } from "./sr";

const ev = (o: Partial<SREvent>): SREvent => ({
  ts: 0, side: "S", kind: "LEAN_CHANGE", strike: 23900, metric_used: "oi", oi: 1000, volume: 5000, pct_oi: 100, pct_vol: 100,
  state_code: "S_STRONG", lean: "STRONG", up_strike: null, up_pct: null, down_strike: null, down_pct: null,
  price: 24010, reason: "", flags: 0, ...o,
});

describe("S/R drawer rows (SR_SPEC section 3)", () => {
  it("names every event kind", () => {
    expect(eventName(ev({ kind: "BASELINE", reason: "prev_close" }), 75)).toBe("Previous-close baseline");
    expect(eventName(ev({ kind: "LEADER_CHANGE", state_code: "S_SHIFT_UP" }), 75)).toBe("Shift up (bottom to top)");
    expect(eventName(ev({ kind: "LEADER_CHANGE", state_code: "R_SHIFT_DOWN" }), 75)).toBe("Shift down (top to bottom)");
    expect(eventName(ev({ kind: "LEAN_CHANGE", lean: "WTB" }), 75)).toBe("Lean change → WTB");
    expect(eventName(ev({ kind: "CHALLENGER_ENTER" }), 75)).toBe("Challenger reached 75%");
    expect(eventName(ev({ kind: "RETAKE" }), 75)).toBe("Retake (previous level back)");
  });

  it("challenger column follows the lean / the entering strike", () => {
    expect(eventChallenger(ev({ lean: "WTT", up_strike: 23950, up_pct: 82, down_strike: 23850, down_pct: 60 }))).toEqual({ strike: 23950, pct: 82 });
    expect(eventChallenger(ev({ lean: "WTB", up_strike: 23950, up_pct: 60, down_strike: 23850, down_pct: 79 }))).toEqual({ strike: 23850, pct: 79 });
    expect(eventChallenger(ev({ lean: "STRONG", up_strike: 23950, up_pct: 60 }))).toBeNull();
    expect(eventChallenger(ev({ kind: "CHALLENGER_ENTER", down_strike: 23800, down_pct: 76 }))).toEqual({ strike: 23800, pct: 76 });
    expect(eventChallenger(ev({ kind: "CHALLENGER_EXIT", reason: "23800.0 fell below 75%" }))).toEqual({ strike: 23800, pct: null });
  });

  it("value is the level's chosen metric", () => {
    expect(metricValue(ev({ metric_used: "volume" }))).toBe(5000);
    expect(metricValue(ev({ metric_used: "oi+vol" }))).toBe(1000);
  });

  it("baseline is pinned first, the rest newest first, only this side", () => {
    const evs = [ev({ ts: 1, kind: "BASELINE" }), ev({ ts: 5 }), ev({ ts: 9 }), ev({ ts: 7, side: "R" })];
    const r = tableRows(evs, "S");
    expect(r.baseline!.ts).toBe(1);
    expect(r.rest.map((e) => e.ts)).toEqual([9, 5]);
  });
});
