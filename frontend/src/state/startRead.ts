// Avoid starting a request for a render React immediately discards (StrictMode).
export function scheduleRead(start: (signal: AbortSignal) => void) {
  const controller = new AbortController();
  const { signal } = controller;
  queueMicrotask(() => {
    if (!signal.aborted) start(signal);
  });
  return () => controller.abort();
}

export function startRead<T>(
  load: (signal: AbortSignal) => Promise<T>,
  accept: (data: T) => void,
  fail: (reason: unknown) => void,
) {
  return scheduleRead(async (signal) => {
    let data: T;
    try {
      data = await load(signal);
    } catch (error) {
      if (!signal.aborted) fail(error);
      return;
    }
    if (!signal.aborted) accept(data);
  });
}
