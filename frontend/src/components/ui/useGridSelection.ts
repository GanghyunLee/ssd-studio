import { useEffect, useRef, useState } from "react";

export interface CellPosition { row: number; column: number }
export interface Selection { anchor: CellPosition; focus: CellPosition }

export function bounds({ anchor, focus }: Selection) {
  return {
    top: Math.min(anchor.row, focus.row), bottom: Math.max(anchor.row, focus.row),
    left: Math.min(anchor.column, focus.column), right: Math.max(anchor.column, focus.column),
  };
}

export function useGridSelection() {
  const [selection, setSelection] = useState<Selection | null>(null);
  const drag = useRef<{ controller: AbortController; pointerId?: number } | null>(null);

  function stop() {
    drag.current?.controller.abort();
    drag.current = null;
  }
  useEffect(() => stop, []);

  function select(focus: CellPosition, extend: boolean) {
    setSelection(previous => ({ anchor: extend && previous ? previous.anchor : focus, focus }));
  }

  function startDrag(focus: CellPosition, extend: boolean, pointerId?: number) {
    stop();
    const controller = new AbortController();
    drag.current = { controller, pointerId };
    const options = { signal: controller.signal, capture: true };
    const endPointer = (event: PointerEvent) => {
      if (pointerId === undefined || event.pointerId === pointerId) stop();
    };
    if (pointerId === undefined) window.addEventListener("mouseup", stop, options);
    else window.addEventListener("pointerup", endPointer, options);
    window.addEventListener("pointercancel", endPointer, options);
    window.addEventListener("blur", stop, { signal: controller.signal });
    select(focus, extend);
  }

  function moveDrag(focus: CellPosition, pointerId?: number) {
    if (!drag.current || drag.current.pointerId !== pointerId) return;
    setSelection(prev => prev && (prev.focus.row !== focus.row || prev.focus.column !== focus.column)
      ? { ...prev, focus } : prev);
  }

  return { selection, setSelection, select, startDrag, moveDrag, stop };
}
