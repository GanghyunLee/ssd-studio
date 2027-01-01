import { act, renderHook } from "@testing-library/react";
import { StrictMode } from "react";
import { expect, it, vi } from "vitest";
import { useResource } from "./useResource";

it("reports a synchronous loader failure instead of leaving the resource pending", async () => {
  const error = new URIError("invalid path");
  const { result } = renderHook(() => useResource("path", () => { throw error; }));
  await act(async () => {});
  expect(result.current).toMatchObject({ status: "error", error });
});

it("reports an abort from the active loader as a failed read", async () => {
  const error = new DOMException("Read stopped", "AbortError");
  const { result } = renderHook(() => useResource("inventory", () => Promise.reject(error)));
  await act(async () => {});
  expect(result.current).toMatchObject({ status: "error", error });
});

it("skips discarded StrictMode reads and ignores responses from an old key", async () => {
  let finish!: (value: string) => void;
  const first = new Promise<string>((resolve) => { finish = resolve; });
  const load = vi.fn((_signal: AbortSignal) => Promise.resolve("new")).mockReturnValueOnce(first);
  const { result, rerender } = renderHook((key: string) => useResource(key, load),
    { initialProps: "first", wrapper: StrictMode });
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);
  await act(async () => rerender("second"));
  expect(load.mock.calls[0]![0].aborted).toBe(true);
  expect(load).toHaveBeenCalledTimes(2);
  await act(async () => finish("stale"));
  expect(result.current.data).toBe("new");
});

it.each(["background", "loading", "clear"] as const)("handles %s reloads through failure", async reloadMode => {
  let reject!: (error: Error) => void;
  const load = vi.fn().mockResolvedValueOnce("old").mockImplementationOnce(() =>
    new Promise((_, fail) => { reject = fail; }));
  const { result } = renderHook(() => useResource("inventory", load, { reloadMode }));
  await act(async () => {});
  expect(result.current.data).toBe("old");
  await act(async () => result.current.reload());
  expect(result.current.status).toBe(reloadMode === "background" ? "ready" : "loading");
  expect(result.current.data).toBe(reloadMode === "clear" ? undefined : "old");
  const error = new Error("offline");
  await act(async () => reject(error));
  expect(result.current.error).toBe(error);
  expect(result.current.status).toBe(reloadMode === "clear" ? "error" : "ready");
  expect(result.current.data).toBe(reloadMode === "clear" ? undefined : "old");
});
