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
