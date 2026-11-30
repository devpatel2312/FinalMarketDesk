import { describe, expect, it } from "vitest";
import { indian } from "./format";
import { levelView } from "./srLevel";

const fmt = (n: number) => indian(n);
const base = { strike: 25800, label: "VOL" as const, value: 308956960, other: { label: "OI", value: 13519415 },
  up_strike: 25900, up_pct: 82.4, down_strike: 25700, down_pct: 61.2 };

describe("support/resistance level display (SR_SPEC sections 1-2)", () => {
  it("WTT shows the challenger ABOVE as a percentage, never the raw value", () => {
    const v = levelView({ ...base, state: { code: "R_WTT" } }, fmt)!;
    expect([v.strike, v.label, v.pct, v.pctStrike, v.pctKind]).toEqual(["25,800", "VOL", "82%", "25,900", "above"]);
    const visible = `${v.strike} ${v.label} ${v.pct} ${v.pctStrike}`;
    expect(visible).not.toContain("30,89,56,960");          // the raw volume is not shown...
    expect(visible).not.toContain("OI");                   // ...nor the other metric
    expect(v.tooltip).toContain("VOL 30,89,56,960");        // both only in the tooltip
    expect(v.tooltip).toContain("OI: 1,35,19,415");
  });
  it("WTB shows the challenger BELOW", () => {
    const v = levelView({ ...base, up_pct: 40, down_pct: 79.6, state: { code: "S_SHIFT_DOWN_WTB" } }, fmt)!;
    expect([v.pct, v.pctStrike, v.pctKind]).toEqual(["80%", "25,700", "below"]);
  });
  it("STRONG (and plain shift) shows the closest any strike gets", () => {
    const v = levelView({ ...base, up_pct: 48, down_pct: 61.2, state: { code: "S_STRONG" } }, fmt)!;
    expect([v.pct, v.pctStrike, v.pctKind]).toEqual(["61%", "25,700", "top challenger"]);
    const s = levelView({ ...base, up_pct: 70, down_pct: 20, state: { code: "R_SHIFT_UP" } }, fmt)!;
    expect([v.label, s.pct, s.pctStrike]).toEqual(["VOL", "70%", "25,900"]);
  });
  it("OI+VOL label, pending challenger and empty input", () => {
    expect(levelView({ ...base, label: "OI+VOL", state: { code: "S_WTT" } }, fmt)!.label).toBe("OI+VOL");
    expect(levelView({ ...base, pending: 25700 }, fmt)!.pending).toBe("25,700");
    expect(levelView({ ...base, pending: null }, fmt)!.pending).toBeNull();
    expect(levelView(null, fmt)).toBeNull();
  });
});
