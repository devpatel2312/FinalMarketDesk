import { describe, expect, it } from "vitest";
import { COLOURS, lighten, stateStyle, STATES } from "./states";
import { contrast } from "./srTokens";

describe("state -> colour table (SR_SPEC section 2)", () => {
  it("matches the agreed table (snapshot)", () => {
    const table = Object.fromEntries(Object.entries(STATES).map(([code, d]) =>
      [code, `${d.colour} ${COLOURS[d.colour].fill}/${COLOURS[d.colour].text}${d.badge ? ` ${d.badge}` : ""}${d.arrow ? ` ${d.arrow}` : ""}`]));
    expect(table).toMatchSnapshot();
  });

  it("support and resistance differ only in STRONG", () => {
    for (const s of ["WTT", "SHIFT_UP", "SHIFT_UP_WTT", "WTB", "SHIFT_DOWN", "SHIFT_DOWN_WTB"])
      expect(STATES[`S_${s}`].colour).toBe(STATES[`R_${s}`].colour);
    expect(STATES.S_STRONG.colour).toBe("G0");
    expect(STATES.R_STRONG.colour).toBe("R0");
  });

  it("every colour passes WCAG AA (4.5:1) for its text", () => {
    for (const [k, c] of Object.entries(COLOURS)) expect(contrast(c.fill, c.text), k).toBeGreaterThanOrEqual(4.5);
  });

  it("shift states carry an arrow, and the x2/x3 badge matches the colour density", () => {
    for (const [code, d] of Object.entries(STATES)) {
      if (code.includes("SHIFT")) expect(d.arrow, code).toBeTruthy();
      if (d.colour === "G2" || d.colour === "R2") expect(d.badge, code).toBe("x2");
      if (d.colour === "G3") expect(d.badge, code).toBe("x3");
    }
  });

  it("dark mode adds a 1px lighter border; fill and text stay the same", () => {
    const dark = stateStyle("S_SHIFT_UP_WTT", true), light = stateStyle("S_SHIFT_UP_WTT", false);
    expect(dark.background).toBe(light.background);
    expect(dark.color).toBe(light.color);
    expect(dark.border).toBe(`1px solid ${lighten("#14532D", 0.45)}`);
    expect(lighten("#000000", 0.5)).toBe("#808080");
  });
});
