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
  return scheduleRead((signal) => read(signal, load, accept, fail));
}

async function read<T, R>(
  signal: AbortSignal,
  load: (signal: AbortSignal) => Promise<T>,
  accept: (data: T) => R,
  fail: (reason: unknown) => R,
) {
  let data: T;
  try {
    data = await load(signal);
  } catch (error) {
    return signal.aborted ? undefined : fail(error);
  }
  return signal.aborted ? undefined : accept(data);
}

// Return the delay after each completed read, or undefined to stop polling.
export function pollRead<T>(
  load: (signal: AbortSignal) => Promise<T>,
  accept: (data: T) => number | undefined,
  fail: (reason: unknown) => number | undefined,
) {
  let timer: number | undefined;
  async function poll(signal: AbortSignal) {
    const delay = await read(signal, load, accept, fail);
    if (!signal.aborted && delay !== undefined) timer = window.setTimeout(() => void poll(signal), delay);
  }
  const stop = scheduleRead(poll);
  return () => {
    stop();
    window.clearTimeout(timer);
  };
}

// Fixed cadence for background checks. Focus and timer ticks share the same pending read.
export function intervalRead<T>(
  interval: number,
  load: (signal: AbortSignal) => Promise<T>,
  onValue?: (value: T | null) => void,
) {
  const controller = new AbortController();
  const { signal } = controller;
  let pending = false;
  async function refresh() {
    if (pending || signal.aborted) return;
    pending = true;
    try {
      await read(signal, load, value => onValue?.(value), () => onValue?.(null));
    } finally {
      pending = false;
    }
  }
  const timer = window.setInterval(refresh, interval);
  return { refresh, stop: () => { window.clearInterval(timer); controller.abort(); } };
}
