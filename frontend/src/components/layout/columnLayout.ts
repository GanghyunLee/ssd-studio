export const CENTRE_MIN_WIDTH = 360;
export const LEFT_MIN_WIDTH = 200;
export const RIGHT_MIN_WIDTH = 300;
export const SEPARATOR_WIDTHS = 2; // Two 1px separators.

export function defaultColumnWidths(viewport: number, dev = false) {
  const preferred = { left: 290, right: dev ? 320 : 535 };
  const spare = viewport - SEPARATOR_WIDTHS - CENTRE_MIN_WIDTH - LEFT_MIN_WIDTH - RIGHT_MIN_WIDTH;
  const leftGrowth = preferred.left - LEFT_MIN_WIDTH;
  const rightGrowth = preferred.right - RIGHT_MIN_WIDTH;
  const fraction = Math.max(0, Math.min(1, spare / (leftGrowth + rightGrowth)));
  return {
    left: LEFT_MIN_WIDTH + leftGrowth * fraction,
    right: RIGHT_MIN_WIDTH + rightGrowth * fraction,
  };
}
