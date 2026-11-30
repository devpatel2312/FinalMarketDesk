/** Support / resistance STATE -> COLOUR. The one file to edit (docs/SR_SPEC.md section 2).
 *
 *  COLOURS: the 7 colour tokens (same fill/text in both themes; WCAG AA checked in states.test.ts).
 *  STATES:  every state code the backend sends -> label, colour token, badge, arrow.
 *  Colour is never the only signal: each chip also shows its label, and shift states an arrow and
 *  an x2 / x3 badge.
 */

export type ColourToken = "G0" | "G1" | "G2" | "G3" | "R0" | "R1" | "R2";

export const COLOURS: Record<ColourToken, { fill: string; text: string; name: string }> = {
  G0: { fill: "#BBF7D0", text: "#14532D", name: "green" },
  G1: { fill: "#22C55E", text: "#052E16", name: "dense green" },
  G2: { fill: "#15803D", text: "#FFFFFF", name: "2x dense green" },
  G3: { fill: "#14532D", text: "#FFFFFF", name: "3x dense green" },
  R0: { fill: "#FECACA", text: "#7F1D1D", name: "red" },
  R1: { fill: "#DC2626", text: "#FFFFFF", name: "dense red" },
  R2: { fill: "#7F1D1D", text: "#FFFFFF", name: "2x dense red" },
};

export interface StateDef {
  label: string;                 // short text on the chip
  colour: ColourToken;
  badge?: "x2" | "x3";           // shown on shift states so colour is never the only signal
  arrow?: "up" | "down";
}

export const STATES: Record<string, StateDef> = {
  // ---------------- support (puts)
  S_STRONG:         { label: "Strong", colour: "G0" },
  S_WTT:            { label: "WTT", colour: "G1" },
  S_SHIFT_UP:       { label: "Shift up", colour: "G2", badge: "x2", arrow: "up" },
  S_SHIFT_UP_WTT:   { label: "Shift up + WTT", colour: "G3", badge: "x3", arrow: "up" },
  S_WTB:            { label: "WTB", colour: "R0" },
  S_SHIFT_DOWN:     { label: "Shift down", colour: "R1", arrow: "down" },
  S_SHIFT_DOWN_WTB: { label: "Shift down + WTB", colour: "R2", badge: "x2", arrow: "down" },
  // ---------------- resistance (calls): only STRONG differs (red)
  R_STRONG:         { label: "Strong", colour: "R0" },
  R_WTT:            { label: "WTT", colour: "G1" },
  R_SHIFT_UP:       { label: "Shift up", colour: "G2", badge: "x2", arrow: "up" },
  R_SHIFT_UP_WTT:   { label: "Shift up + WTT", colour: "G3", badge: "x3", arrow: "up" },
  R_WTB:            { label: "WTB", colour: "R0" },
  R_SHIFT_DOWN:     { label: "Shift down", colour: "R1", arrow: "down" },
  R_SHIFT_DOWN_WTB: { label: "Shift down + WTB", colour: "R2", badge: "x2", arrow: "down" },
};

/** Long description for tooltips: "Shift up (bottom to top)". */
export function stateTitle(code: string): string {
  const d = STATES[code];
  if (!d) return code;
  const dir = d.arrow === "up" ? " (bottom to top)" : d.arrow === "down" ? " (top to bottom)" : "";
  return `${code.startsWith("S_") ? "Support" : "Resistance"}: ${d.label}${dir} - ${COLOURS[d.colour].name}`;
}

/** Mix a hex colour with white (amount 0..1) - used for the 1px lighter border in dark mode. */
export function lighten(hex: string, amount: number): string {
  const n = parseInt(hex.slice(1), 16);
  const ch = [n >> 16, (n >> 8) & 255, n & 255].map((c) => Math.round(c + (255 - c) * amount));
  return `#${ch.map((c) => c.toString(16).padStart(2, "0")).join("").toUpperCase()}`;
}

/** Chip style for a state. Dark mode: same fill/text + a 1px lighter border.
 *  Light mode: the pale tokens (G0, R0) get a thin border in their text colour so they stand out on white. */
export function stateStyle(code: string, dark: boolean): { background: string; color: string; border: string } {
  const d = STATES[code];
  const c = COLOURS[d?.colour ?? "G0"];
  const border = dark ? lighten(c.fill, 0.45) : d && (d.colour === "G0" || d.colour === "R0") ? c.text : c.fill;
  return { background: c.fill, color: c.text, border: `1px solid ${border}` };
}
