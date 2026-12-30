import { useEffect, useState } from "react";

export function useUsageStatus<T>(
  read: ((signal: AbortSignal) => Promise<T>) | undefined,
  interval: number,
  lastFinishedRun?: string | null,
) {
  const [value, setValue] = useState<T | null>(null);

  useEffect(() => {
    if (!read) return;
    const controller = new AbortController();
    let pending = false;
    const refresh = async () => {
      if (pending || controller.signal.aborted) return;
      pending = true;
      try {
        const value = await read(controller.signal);
        if (!controller.signal.aborted) setValue(value);
      } catch {
        if (!controller.signal.aborted) setValue(null);
      } finally {
        pending = false;
      }
    };

    // Skip the initial read when StrictMode immediately cleans up this effect.
    queueMicrotask(refresh);
    const timer = window.setInterval(refresh, interval);
    window.addEventListener("focus", refresh);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [read, interval, lastFinishedRun]);

  return read ? value : null;
}
