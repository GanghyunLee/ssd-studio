import { useEffect, useState } from "react";
import { intervalRead } from "../../state/startRead";

export function useUsageStatus<T>(
  read: ((signal: AbortSignal) => Promise<T>) | undefined,
  interval: number,
  lastFinishedRun?: string | null,
) {
  const [value, setValue] = useState<T | null>(null);

  useEffect(() => {
    if (!read) return;
    const { refresh, stop } = intervalRead(interval, read, setValue);
    // Skip the initial read when StrictMode immediately cleans up this effect.
    queueMicrotask(refresh);
    window.addEventListener("focus", refresh);
    return () => {
      stop();
      window.removeEventListener("focus", refresh);
    };
  }, [read, interval, lastFinishedRun]);

  return read ? value : null;
}
