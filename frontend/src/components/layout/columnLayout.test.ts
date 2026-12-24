import { describe, expect, it } from "vitest";
import { defaultColumnWidths } from "./columnLayout";

describe("default column widths", () => {
  it("leaves more space for the central Dev conversation", () => {
    expect(defaultColumnWidths(1280, true)).toEqual({ left: 290, right: 320 });
    expect(defaultColumnWidths(862, true)).toEqual({ left: 200, right: 300 });
  });

  it.each([1187, 1280, 1920])("uses the reference widths at %dpx", (viewport) => {
    expect(defaultColumnWidths(viewport)).toEqual({ left: 290, right: 535 });
  });

  it.each([862, 1024, 1186])("leaves room for the centre at %dpx", (viewport) => {
    const { left, right } = defaultColumnWidths(viewport);
    expect(left).toBeGreaterThanOrEqual(200);
    expect(right).toBeGreaterThanOrEqual(300);
    expect(viewport - 2 - left - right).toBeCloseTo(360);
  });
});
