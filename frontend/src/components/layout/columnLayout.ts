import type { Layout } from "react-resizable-panels";

export const CENTRE_MIN_WIDTH = 360;
const SEPARATORS = 2; // Two 1px separators.
const original = { left: 264, right: 392 };
const previous = { left: 290, right: 470.4 };
const preferred = { left: 377, right: 658.56 };

function fitWidths(groupWidth: number, target: typeof original) {
  const extra = groupWidth - CENTRE_MIN_WIDTH - original.left - original.right;
  const growth = target.left + target.right - original.left - original.right;
  if (extra <= 0) return original;
  if (extra >= growth) return target;
  return {
    left: original.left + (target.left - original.left) * extra / growth,
    right: original.right + (target.right - original.right) * extra / growth,
  };
}

export function defaultColumnWidths(viewport: number) {
  return fitWidths(viewport - SEPARATORS, preferred);
}

// The panel library rounds saved percentages to three decimal places.
function matchesWidths(left: number, right: number, width: number, sides: typeof original) {
  return Math.abs(left - sides.left * 100 / width) <= 0.0005 &&
    Math.abs(right - sides.right * 100 / width) <= 0.0005;
}

export function isPreviousColumnDefault(layout: Layout | undefined): boolean {
  if (!layout?.left || !layout.right || !layout.centre) return false;
  const sidePercent = layout.left + layout.right;
  const originalGroup = Math.round((original.left + original.right) * 100 / sidePercent);
  const previousGroup = Math.round((previous.left + previous.right) * 100 / sidePercent);
  const narrowGroup = Math.round(CENTRE_MIN_WIDTH * 100 / layout.centre);
  return matchesWidths(layout.left, layout.right, originalGroup, original) ||
    matchesWidths(layout.left, layout.right, previousGroup, previous) ||
    matchesWidths(layout.left, layout.right, narrowGroup, fitWidths(narrowGroup, previous));
}
