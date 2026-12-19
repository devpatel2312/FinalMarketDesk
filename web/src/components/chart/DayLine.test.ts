import { expect, it } from "vitest";
import { type Point, withLive } from "./DayLine";

it("adds the live values after the loaded ones, one per minute and in order", () => {
  const loaded: Point[] = [[60_000, 1], [120_000, 2]];
  expect(withLive(loaded, new Map([[1, [90_000, 9]], [3, [185_000, 4]], [2, [130_000, 3]]] as [number, Point][]))).toEqual([...loaded, [130_000, 3], [185_000, 4]]);
  expect(withLive(loaded, new Map([[3, [185_000, 4]]] as [number, Point][]), 180_000)).toBe(loaded);       // after the close
  expect(withLive(loaded, new Map())).toBe(loaded);
});
