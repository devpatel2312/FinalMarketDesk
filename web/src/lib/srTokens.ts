/** Colour tokens for the S/R engine (docs/sr-engine-spec.md section 10). WCAG AA checked in
 *  src/lib/srTokens.test.ts. Every chip shows colour + icon + text, never colour alone. */
import {
  AlertTriangle, ArrowDown, ArrowDownRight, ArrowUp, ArrowUpRight, ChevronsDown, ChevronsUp, Minus, MoveVertical,
  type LucideIcon,
} from "lucide-react";
import type { CSSProperties } from "react";

export type Token = "extreme_bullish" | "bullish" | "slightly_bullish" | "neutral" | "confusion" | "slightly_bearish"
  | "bearish" | "blood_bath" | "extreme_blood_bath";

export interface Swatch { fill: string; text: string; border?: string; hatch?: boolean }

export const TOKENS: Record<"light" | "dark", Record<Token, Swatch>> = {
  light: {
    extreme_bullish: { fill: "#14532D", text: "#FFFFFF" },
    bullish: { fill: "#15803D", text: "#FFFFFF" },
    slightly_bullish: { fill: "#DCFCE7", text: "#166534", border: "#166534" },
    neutral: { fill: "#E5E7EB", text: "#374151", border: "#374151" },
    confusion: { fill: "#FEF3C7", text: "#92400E", border: "#92400E", hatch: true },
    slightly_bearish: { fill: "#FEE2E2", text: "#991B1B", border: "#991B1B" },
    bearish: { fill: "#B91C1C", text: "#FFFFFF" },
    blood_bath: { fill: "#7F1D1D", text: "#FFFFFF" },
    extreme_blood_bath: { fill: "#450A0A", text: "#FFFFFF", border: "#EF4444" },
  },
  dark: {
    extreme_bullish: { fill: "#166534", text: "#FFFFFF", border: "#22C55E" },
    bullish: { fill: "#15803D", text: "#FFFFFF" },
    slightly_bullish: { fill: "#0F2A1A", text: "#4ADE80", border: "#4ADE80" },
    neutral: { fill: "#1F2937", text: "#E5E7EB", border: "#6B7280" },
    confusion: { fill: "#3A2E0A", text: "#FCD34D", border: "#FCD34D", hatch: true },
    slightly_bearish: { fill: "#2A1212", text: "#FCA5A5", border: "#FCA5A5" },
    bearish: { fill: "#B91C1C", text: "#FFFFFF" },
    blood_bath: { fill: "#7F1D1D", text: "#FFFFFF" },
    extreme_blood_bath: { fill: "#450A0A", text: "#FFFFFF", border: "#F87171" },
  },
};

export const ICONS: Record<string, LucideIcon> = {
  up: ArrowUp, up2: ChevronsUp, up3: ChevronsUp, down: ArrowDown, down2: ChevronsDown, down3: ChevronsDown,
  steady: Minus, both: MoveVertical, recover: ArrowUpRight, relapse: ArrowDownRight,
  warn_down: AlertTriangle, warn_down2: AlertTriangle,
};

export function isDark(): boolean {
  return typeof document !== "undefined" && document.documentElement.classList.contains("dark");
}

export function swatch(token: string, dark = isDark()): Swatch {
  return TOKENS[dark ? "dark" : "light"][token as Token] ?? TOKENS[dark ? "dark" : "light"].neutral;
}

/** Inline style for a chip/fill in the given token. */
export function tokenStyle(token: string, dark = isDark()): CSSProperties {
  const s = swatch(token, dark);
  return {
    background: s.hatch
      ? `repeating-linear-gradient(135deg, ${s.fill} 0 6px, color-mix(in srgb, ${s.fill} 82%, ${s.text}) 6px 8px)`
      : s.fill,
    color: s.text,
    border: s.border ? `1px solid ${s.border}` : "1px solid transparent",
  };
}

// ---------------------------------------------------------------- WCAG contrast (used by tests)
function lum(hex: string): number {
  const h = hex.replace("#", "");
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(a: string, b: string): number {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}
