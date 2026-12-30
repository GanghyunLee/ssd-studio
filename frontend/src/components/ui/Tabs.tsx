import type { ComponentProps, KeyboardEvent } from "react";

type TabProps = Omit<ComponentProps<"button">, "type" | "role" | "aria-selected"> & { selected: boolean };

export function TabButton({ selected, tabIndex = selected ? 0 : -1, ...props }: TabProps) {
  return <button type="button" role="tab" aria-selected={selected} tabIndex={tabIndex} {...props} />;
}

// The caller owns activation and focus (some panels must mount before they can receive focus).
export function tabDestination<T>(
  event: KeyboardEvent, tabs: readonly T[], index: number, axis: "horizontal" | "vertical" = "horizontal",
): T | undefined {
  if (!tabs.length) return;
  let next: number;
  switch (event.key) {
    case axis === "vertical" ? "ArrowUp" : "ArrowLeft": next = (index + tabs.length - 1) % tabs.length; break;
    case axis === "vertical" ? "ArrowDown" : "ArrowRight": next = (index + 1) % tabs.length; break;
    case "Home": next = 0; break;
    case "End": next = tabs.length - 1; break;
    default: return;
  }
  event.preventDefault();
  return tabs[next];
}
