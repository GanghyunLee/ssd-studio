import type { Layout } from "react-resizable-panels";

export const CENTRE_MIN_WIDTH = 360;
const SEPARATORS = 2; // Two 1px separators.
const previous = { left: 264, right: 392 };
const preferred = { left: 290, right: 470.4 };

export function defaultColumnWidths(viewport: number) {
  // Grow both sides only into space left after the centre and the old sidebars.
  const extra = viewport - SEPARATORS - CENTRE_MIN_WIDTH - previous.left - previous.right;
  const growth = preferred.left + preferred.right - previous.left - previous.right;
  if (extra <= 0) return previous;
  if (extra >= growth) return preferred;
  return {
    left: previous.left + (preferred.left - previous.left) * extra / growth,
    right: previous.right + (preferred.right - previous.right) * extra / growth,
  };
}

// The library saved even untouched layouts. Match both previous sizes at the
// same group width, allowing for percentages rounded to three decimal places.
export function isPreviousColumnDefault(layout: Layout | undefined): boolean {
  if (!layout?.left || !layout.right || !layout.centre) return false;
  const width = Math.round((previous.left + previous.right) * 100 / (layout.left + layout.right));
  return Math.abs(layout.left - previous.left * 100 / width) <= 0.0005 &&
    Math.abs(layout.right - previous.right * 100 / width) <= 0.0005;
}
