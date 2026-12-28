// Avoid starting a Git process for a render React immediately discards (StrictMode).
export function startGitRead<T>(
  load: (signal: AbortSignal) => Promise<T>,
  accept: (data: T) => void,
  fail: (reason: unknown) => void,
) {
  const controller = new AbortController();
  const { signal } = controller;
  queueMicrotask(() => {
    if (signal.aborted) return;
    void load(signal).then(
      (data) => { if (!signal.aborted) accept(data); },
      (reason) => { if (!signal.aborted) fail(reason); },
    );
  });
  return () => controller.abort();
}

// Status snapshots and patches can each be several MB. Bound the two caches separately.
export function remember<T>(cache: Map<string, T>, key: string, data: T) {
  cache.delete(key);
  cache.set(key, data);
  if (cache.size > 8) cache.delete(cache.keys().next().value!);
}
