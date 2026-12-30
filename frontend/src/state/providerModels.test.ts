import { expect, it, vi } from "vitest";
import { studioApi, type ProviderModels } from "../api";
import { ModelList, runtimeKey, usesPreviousMount } from "./providerModels";

it("releases the previous mount in a new tab without fetching models again", async () => {
  const data = { catalog: null, models: [], revision: "2", isolated_available: true, previous_mounts: ["/old"] };
  const getModels = vi.fn().mockResolvedValue(data);
  const getModelMounts = vi.fn().mockResolvedValue({ revision: "2", previous_mounts: [] });
  const models = new ModelList({ ...studioApi, getModels, getModelMounts }, "lab");
  await models.read();
  expect((await models.forRuntime("/old")).previous_mounts).toEqual(["/old"]);
  await models.checkMounts();
  await models.checkMounts();
  expect((await models.forRuntime("/old")).previous_mounts).toEqual([]);
  expect(getModelMounts).toHaveBeenCalledTimes(1);
  expect(getModels).toHaveBeenCalledTimes(1);
});

it("pins an in-flight initial lookup across panels until the workspace is idle", async () => {
  let resolve!: (data: ProviderModels) => void;
  const pending = new Promise<ProviderModels>((done) => { resolve = done; });
  const first = { catalog: null, models: [], revision: "1", isolated_available: true };
  const next = { ...first, revision: "2" };
  const getModels = vi.fn().mockReturnValueOnce(pending).mockResolvedValueOnce(next);
  const models = new ModelList({ ...studioApi, getModels }, "lab");
  const release = models.hold("workspace");
  await models.reload();
  const releaseNew = models.hold("workspace");
  resolve(first);
  release();
  expect(await models.forRuntime("workspace")).toBe(first);
  expect(await models.forRuntime("another")).toBe(next);
  releaseNew();
  expect(await models.forRuntime("workspace")).toBe(next);
  expect(getModels).toHaveBeenCalledTimes(2);
});

it("matches pinned models and previous mounts by project even at a shared URL", async () => {
  const url = "/dev-agent/w1/lab";
  const old = { catalog: null, models: [], revision: "1", isolated_available: true };
  const data = { ...old, revision: "2", previous_mounts: [url], previous_mount_projects: { [url]: "p1" } };
  const getModels = vi.fn().mockResolvedValueOnce(old).mockResolvedValueOnce(data);
  const getModelMounts = vi.fn().mockResolvedValue({ ...data, previous_mount_projects: { [url]: "p2" } });
  const models = new ModelList({ ...studioApi, getModels, getModelMounts }, "lab");
  await models.read();
  const release = models.hold(runtimeKey(url, "p1"));
  await models.reload();
  expect(await models.forRuntime(runtimeKey(url, "p1"))).toBe(old);
  expect(await models.forRuntime(runtimeKey(url, "p2"))).toBe(data);
  expect(usesPreviousMount(data, url, "p1")).toBe(true);
  expect(usesPreviousMount(data, url, "p2")).toBe(false);
  release();
  await models.checkMounts();
  expect(usesPreviousMount(await models.forRuntime(runtimeKey(url, "p2")), url, "p2")).toBe(true);
});

function mockPollingClock() {
  vi.useFakeTimers();
  return vi.spyOn(AbortSignal, "timeout").mockImplementation(ms => {
    const controller = new AbortController();
    window.setTimeout(() => controller.abort(), ms);
    return controller.signal;
  });
}

function stalledRead(_id: string, signal?: AbortSignal) {
  return new Promise<never>((_, reject) => signal?.addEventListener("abort", () => reject(signal.reason)));
}

it("shares mount polling until the last active panel leaves and retries transient errors", async () => {
  const deadline = mockPollingClock();
  try {
    const data = { revision: "1", previous_mounts: ["/old"] };
    const getModelMounts = vi.fn(stalledRead).mockRejectedValueOnce(new Error("offline"));
    const models = new ModelList({ ...studioApi, getModels: vi.fn().mockResolvedValue(data), getModelMounts }, "lab");
    await models.read();
    const first = models.watchMounts();
    const second = models.watchMounts();
    await vi.advanceTimersByTimeAsync(3000);
    expect(getModelMounts).toHaveBeenCalledTimes(1);
    first();
    await vi.advanceTimersByTimeAsync(3000);
    expect(getModelMounts).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(27_000);
    expect(getModelMounts).toHaveBeenCalledTimes(2);
    expect(deadline).toHaveBeenCalledWith(30_000);
    await vi.advanceTimersByTimeAsync(6000);
    expect(getModelMounts.mock.calls[1]![1]?.aborted).toBe(true);
    expect(getModelMounts).toHaveBeenCalledTimes(3);
    second();
    expect(getModelMounts.mock.calls[2]![1]?.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(getModelMounts).toHaveBeenCalledTimes(3);
  } finally {
    vi.restoreAllMocks();
    vi.useRealTimers();
  }
});

it("resumes mount checks after a manual reload supersedes a stalled revision update", async () => {
  const data = { revision: "1", previous_mounts: ["/old"] };
  const getModels = vi.fn().mockResolvedValueOnce(data).mockReturnValueOnce(new Promise(() => {}))
    .mockResolvedValueOnce({ ...data, revision: "2" });
  const getModelMounts = vi.fn().mockResolvedValue({ revision: "2", previous_mounts: [] });
  const models = new ModelList({ ...studioApi, getModels, getModelMounts }, "lab");
  await models.read();
  await models.checkMounts();
  expect(models.snapshot().pending).toBe(true);
  expect(getModels.mock.calls[1]![1]).toBeInstanceOf(AbortSignal);
  await models.reload();
  await models.checkMounts();
  expect(models.snapshot().data?.previous_mounts).toEqual([]);
});

it("retries a timed-out model update on the next mount poll without a manual reload", async () => {
  mockPollingClock();
  try {
    const data = { revision: "1", previous_mounts: ["/old"] };
    const next = { revision: "2", previous_mounts: [] };
    const getModels = vi.fn().mockResolvedValueOnce(data).mockImplementationOnce(stalledRead).mockResolvedValueOnce(next);
    // Finish the mount lookup between ticks so the timeout and retry are distinct.
    const getModelMounts = vi.fn().mockImplementationOnce(() =>
      new Promise(resolve => window.setTimeout(() => resolve(next), 100))).mockResolvedValue(next);
    const models = new ModelList({ ...studioApi, getModels, getModelMounts }, "lab");
    await models.read();
    const stop = models.watchMounts();
    await vi.advanceTimersByTimeAsync(33_099);
    expect(models.snapshot().pending).toBe(true);
    await vi.advanceTimersByTimeAsync(1);
    expect(models.snapshot().pending).toBe(false);
    expect(getModelMounts).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(3000);
    expect(getModelMounts).toHaveBeenCalledTimes(2);
    expect(models.snapshot().data).toBe(next);
    stop();
  } finally {
    vi.restoreAllMocks();
    vi.useRealTimers();
  }
});
