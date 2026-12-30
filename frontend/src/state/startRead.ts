// Avoid starting a request for a render React immediately discards (StrictMode).
export function startRead<T>(
  load: (signal: AbortSignal) => Promise<T>,
  accept: (data: T) => void,
  fail: (reason: unknown) => void,
) {
  const controller = new AbortController();
  const { signal } = controller;
  queueMicrotask(async () => {
    if (signal.aborted) return;
    let data: T;
    try {
      data = await load(signal);
    } catch (error) {
      if (!signal.aborted) fail(error);
      return;
    }
    if (!signal.aborted) accept(data);
  });
  return () => controller.abort();
}
