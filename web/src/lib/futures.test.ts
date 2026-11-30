import { describe, expect, it } from "vitest";
import { basisTone, chipView, dteText, reasonText, signed, signedPct, type FutureRow } from "./futures";

const row = (o: Partial<FutureRow>): FutureRow => ({
  id: "NSE:NIFTY:FUT:2026-12-29", label: "DEC FUT", kind: "future", expiry: "2026-12-29", days_to_expiry: 30, lot_size: 75,
  price: 24580, change: 100, change_pct: 0.408, basis_points: 130, basis_pct: 0.532, last_tick_ts: 1,
  missing: null, basis_missing: null, ...o,
});

describe("futures chips (TASK 4)", () => {
  it("signs every difference so premium / discount reads without colour", () => {
    expect(signed(130, 2, "indian")).toBe("+130.00");
    expect(signed(-50.25, 2, "indian")).toBe("−50.25");
    expect(signed(0, 2, "indian")).toBe("±0.00");
    expect(signed(1234.5, 2, "indian")).toBe("+1,234.50");
    expect(signedPct(0.532)).toBe("+0.53%");
    expect(signedPct(-0.204)).toBe("−0.20%");
    expect(signed(null, 2, "intl")).toBe("--");
  });

  it("premium is green, discount red", () => {
    expect(basisTone(130)).toBe("up");
    expect(basisTone(-1)).toBe("down");
    expect(basisTone(0)).toBe("flat");
    expect(basisTone(null)).toBe("none");
  });

  it("formats a full chip", () => {
    const v = chipView(row({}), "indian");
    expect(v).toMatchObject({ label: "DEC FUT", price: "24,580.00", change: "+100.00 (+0.41%)", basis: "+130.00", basisPct: "+0.53%", tone: "up", dte: "30d" });
    expect(v.basisTitle).toContain("premium");
    expect(chipView(row({ basis_points: -40, basis_pct: -0.16 }), "indian").basisTitle).toContain("discount");
  });

  it("missing price shows -- with the reason, never hidden", () => {
    const v = chipView(row({ price: null, change: null, change_pct: null, basis_points: null, basis_pct: null, missing: "not subscribed", basis_missing: "not subscribed" }), "indian");
    expect(v.price).toBe("--");
    expect(v.basis).toBe("--");
    expect(v.priceTitle).toMatch(/^Not subscribed/);
    expect(v.basisTitle).toMatch(/^Not subscribed/);
    expect(reasonText("market closed")).toMatch(/^Market closed/);
    expect(reasonText("no tick yet")).toMatch(/^No tick yet/);
  });

  it("days to expiry", () => {
    expect(dteText({ kind: "perp", days_to_expiry: null })).toBe("perpetual");
    expect(dteText({ kind: "future", days_to_expiry: 0 })).toBe("expires today");
    expect(dteText({ kind: "future", days_to_expiry: 58 })).toBe("58d");
  });
});
