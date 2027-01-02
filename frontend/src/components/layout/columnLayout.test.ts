import { describe, expect, it } from "vitest";
import { defaultColumnWidths } from "./columnLayout";

describe("default column widths", () => {
  it.each([1920, 2560])("uses the reference widths at %dpx", (viewport) => {
    expect(defaultColumnWidths(viewport)).toEqual({ left: 290, right: 480 });
  });

  it.each([
    [1024, 200, 300],
    [1186, 200, 320],
    [1187, 200, 320],
    [1280, 205, 346],
    [1366, 219, 369],
  ])("scales the sidebars at %dpx", (viewport, left, right) => {
    expect(defaultColumnWidths(viewport)).toEqual({ left, right });
    expect(viewport - 2 - left - right).toBeGreaterThanOrEqual(360);
  });

  it("leaves room for the centre at the minimum supported width", () => {
    const viewport = 862;
    const { left, right } = defaultColumnWidths(viewport);
    expect(left).toBeGreaterThanOrEqual(200);
    expect(right).toBeGreaterThanOrEqual(300);
    expect(viewport - 2 - left - right).toBeCloseTo(360);
  });
});
