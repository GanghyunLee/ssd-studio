import { expect, it, vi } from "vitest";
import { studioApi, type ProviderModels } from "../api";
import { ModelList } from "./providerModels";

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
