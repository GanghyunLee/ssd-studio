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

// Small repositories should not evict each other just because there are many tabs.
// Bound snapshots and patches separately by their approximate serialized size.
export class GitReadCache<T extends object> {
  private readonly entries = new Map<string, { data: T; size: number }>();
  private readonly pending = new Map<string, { promise: Promise<T>; signal: AbortSignal }>();
  private lifetime = new AbortController();
  private size = 0;
  private full = false;

  constructor(private readonly budget = 16 * 1024 * 1024) {}

  get(key: string) {
    return this.entries.get(key)?.data;
  }

  touch(key: string) {
    const cached = this.entries.get(key);
    if (!cached) return;
    this.entries.delete(key);
    this.entries.set(key, cached);
  }

  clear() {
    this.lifetime.abort();
    this.lifetime = new AbortController();
    this.entries.clear();
    this.pending.clear();
    this.size = 0;
    this.full = false;
  }

  // Repository reads survive tab changes. A one-off patch can opt into cancellation.
  read(key: string, load: (signal: AbortSignal) => Promise<T>, signal = this.lifetime.signal): Promise<T> {
    return this.request(key, load, signal, true);
  }

  async preload(key: string, load: (signal: AbortSignal) => Promise<T>) {
    if (!this.full) await this.request(key, load, this.lifetime.signal, false);
  }

  private request(key: string, load: (signal: AbortSignal) => Promise<T>, signal: AbortSignal, foreground: boolean): Promise<T> {
    const cached = this.entries.get(key);
    if (cached) {
      if (foreground) this.touch(key);
      return Promise.resolve(cached.data);
    }
    const existing = this.pending.get(key);
    if (existing && !existing.signal.aborted) return existing.promise;
    const generation = this.lifetime.signal;
    const promise = load(signal).then((data) => {
      if (signal.aborted || generation.aborted) return data;
      const size = JSON.stringify(data).length;
      if (this.size + size > this.budget && !foreground) {
        this.full = true;
        return data;
      }
      if (size > this.budget) return data;
      while (this.entries.size && this.size + size > this.budget) {
        const [oldest, entry] = this.entries.entries().next().value!;
        this.size -= entry.size;
        this.entries.delete(oldest);
      }
      this.entries.set(key, { data, size });
      this.size += size;
      return data;
    }).finally(() => {
      if (this.pending.get(key)?.promise === promise) this.pending.delete(key);
    });
    this.pending.set(key, { promise, signal });
    return promise;
  }
}
