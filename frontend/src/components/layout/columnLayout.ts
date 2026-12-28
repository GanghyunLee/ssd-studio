export const CENTRE_MIN_WIDTH = 360;
export const LEFT_MIN_WIDTH = 200;
export const RIGHT_MIN_WIDTH = 300;
export const SEPARATOR_WIDTHS = 2; // Two 1px separators.

export function defaultColumnWidths(viewport: number) {
  return {
    left: Math.max(LEFT_MIN_WIDTH, Math.min(290, Math.round(viewport * 0.16))),
    right: Math.max(RIGHT_MIN_WIDTH, Math.min(535, Math.round(viewport * 0.29))),
  };
}
