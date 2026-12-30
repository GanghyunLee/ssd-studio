import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useUsageStatus } from "./useUsageStatus";

it("starts only one initial request under StrictMode", async () => {
  const read = vi.fn(async () => 42);
  const { result, unmount } = renderHook(() => useUsageStatus(read, 1000), { reactStrictMode: true });
  await act(async () => {});
  expect(read).toHaveBeenCalledTimes(1);
  expect(result.current).toBe(42);
  unmount();
});

it("coalesces focus and timer refreshes and ignores an older run's late response", async () => {
  vi.useFakeTimers();
  try {
    let finish!: (value: number) => void;
    const read = vi.fn((_signal: AbortSignal) => Promise.resolve(37))
      .mockImplementationOnce(() => new Promise<number>((resolve) => { finish = resolve; }));
    const { result, rerender, unmount } = renderHook((run) => useUsageStatus(read, 1000, run),
      { initialProps: "first" });
    window.dispatchEvent(new Event("focus"));
    vi.advanceTimersByTime(1000);
    expect(read).toHaveBeenCalledTimes(1);
    await act(async () => rerender("second"));
    expect(read.mock.calls[0]![0].aborted).toBe(true);
    await act(async () => finish(10));
    expect(result.current).toBe(37);
    await act(async () => { window.dispatchEvent(new Event("focus")); });
    expect(read).toHaveBeenCalledTimes(3);
    await act(async () => { vi.advanceTimersByTime(1000); });
    expect(read).toHaveBeenCalledTimes(4);
    unmount();
    window.dispatchEvent(new Event("focus"));
    vi.advanceTimersByTime(1000);
    expect(read).toHaveBeenCalledTimes(4);
  } finally {
    vi.useRealTimers();
  }
});
