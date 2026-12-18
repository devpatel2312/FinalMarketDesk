/** Support / resistance events: what each one is called and what it means (docs/SR_SPEC.md section 3).
 *  EVENTS is the one place to edit a signal or its colour. */
import type { SREvent } from "./sr";
import type { ColourToken } from "./states";

type Side = "S" | "R";
interface Meaning { signal: string; colour: ColourToken; up: boolean }

const bull = (signal: string, colour: ColourToken): Meaning => ({ signal, colour, up: true });
const bear = (signal: string, colour: ColourToken): Meaning => ({ signal, colour, up: false });

const EVENTS: Record<string, Meaning> = {
  // the level has not moved
  WTT: bull("Bullish", "G1"),
  WTB: bear("Bearish", "R0"),
  // it moved down, from a higher strike
  TOP_SHIFT: bear("2× Bearish", "R1"),
  TOP_STRONG: bear("Blood Bath", "R2"),
  TOP_WTT: bull("Bullish", "G1"),
  TOP_WTB: bear("2× Blood Bath", "R2"),
  // it moved up, from a lower strike
  BOTTOM_SHIFT: bull("2× Bullish", "G2"),
  BOTTOM_STRONG: bull("Bull Run", "G3"),
  BOTTOM_WTB: bear("Bearish", "R0"),
  BOTTOM_WTT: bull("2× Bull Run", "G3"),
};
const STRONG: Record<Side, Meaning> = { S: bull("Slightly Bullish", "G0"), R: bear("Slightly Bearish", "R0") };

/** "Sup (WTT) Shifted from Bottom" with its signal. */
export function describe(e: Pick<SREvent, "side" | "state" | "origin">): Meaning & { name: string } {
  const s = e.side === "S" ? "Sup" : "Res", st = e.state === "STRONG" ? "Strong" : e.state;
  if (!e.origin) return { name: `${st} ${s}`, ...(e.state === "STRONG" ? STRONG[e.side] : EVENTS[e.state]) };
  const from = `Shifted from ${e.origin === "TOP" ? "Top" : "Bottom"}`;
  return { name: e.state === "SHIFT" ? `${s} ${from}` : `${s} (${st}) ${from}`, ...EVENTS[`${e.origin}_${e.state}`] };
}

/** One side's events for the chosen rise of the previous strike, newest first. */
export const tableRows = (events: SREvent[], side: Side, rise: number): SREvent[] =>
  events.filter((e) => e.side === side && (!e.rises || e.rises.includes(rise))).reverse().sort((a, b) => b.ts - a.ts);
