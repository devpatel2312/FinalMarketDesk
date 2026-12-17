import { expect, it } from "vitest";
import { tableRows } from "../components/sr/SRDrawer";
import type { SREvent } from "./sr";

it("shows one side, newest first", () => {
  const ev = (ts: number, side: "S" | "R"): SREvent => ({ ts, side, strike: 23900, state: "STRONG", challenger: null, pct: null });
  expect(tableRows([ev(1, "S"), ev(5, "S"), ev(7, "R"), ev(9, "S")], "S").map((e) => e.ts)).toEqual([9, 5, 1]);
});
