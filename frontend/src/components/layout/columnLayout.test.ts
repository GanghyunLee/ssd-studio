import { describe, expect, it } from "vitest";
import { defaultColumnWidths, isPreviousColumnDefault } from "./columnLayout";

describe("default column widths", () => {
  it("widens the project sidebar and adds 20% to the agent sidebar", () => {
    const widths = defaultColumnWidths(1264);
    expect(widths.left).toBe(290);
    expect(widths.right).toBeCloseTo(392 * 1.2);
  });

  it("keeps the centre usable and avoids collapsing the project sidebar on narrow screens", () => {
    const widths = defaultColumnWidths(1024);
    expect(widths.left).toBeGreaterThan(264);
    expect(widths.right).toBeGreaterThan(392);
    expect(1024 - 2 - widths.left - widths.right).toBeCloseTo(360);
    expect(defaultColumnWidths(900)).toEqual({ left: 264, right: 392 });
  });
});

describe("saved column widths", () => {
  it.each([898, 1022, 1262, 1438, 1918, 3838])("recognises the old defaults at %dpx", (width) => {
    const percent = (px: number) => Number((px * 100 / width).toFixed(3));
    expect(isPreviousColumnDefault({
      left: percent(264), centre: percent(width - 656), right: percent(392),
    })).toBe(true);
  });

  it("preserves resized, collapsed and missing layouts", () => {
    expect(isPreviousColumnDefault({ left: 20.919, centre: 43.899, right: 35.182 })).toBe(false);
    expect(isPreviousColumnDefault({ left: 0, centre: 69, right: 31 })).toBe(false);
    expect(isPreviousColumnDefault({ left: 22, centre: 78, right: 0 })).toBe(false);
    expect(isPreviousColumnDefault(undefined)).toBe(false);
  });
});
