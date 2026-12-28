import { expect, it } from "vitest";
import { GitReadCache } from "./gitReads";

it("stops preloading at the size budget without evicting foreground tabs", async () => {
  const cache = new GitReadCache<{ value: string }>(30);
  const load = async () => ({ value: "abc" });
  await cache.read("first", load);
  await cache.preload("second", load);
  await cache.preload("large", async () => ({ value: "too big" }));
  await cache.preload("later", async () => { throw new Error("unexpected background read"); });
  expect(cache.get("large")).toBeUndefined();
  expect(cache.get("first")).toEqual({ value: "abc" });
  cache.touch("first");
  await cache.read("later", load);
  expect(cache.get("first")).toBeDefined();
  expect(cache.get("second")).toBeUndefined();
  expect(cache.get("later")).toBeDefined();
});

it("returns an oversized foreground result without displacing other tabs", async () => {
  const cache = new GitReadCache<{ value: string }>(30);
  await cache.preload("small", async () => ({ value: "abc" }));
  const large = { value: "x".repeat(50) };
  expect(await cache.read("large", async () => large)).toBe(large);
  expect(cache.get("large")).toBeUndefined();
  expect(cache.get("small")).toEqual({ value: "abc" });
});

it("does not let a response from before a refresh overwrite a fresh checkout", async () => {
  const cache = new GitReadCache<{ branch: string }>();
  let finish!: (value: { branch: string }) => void;
  const old = cache.preload("module", () => new Promise((resolve) => { finish = resolve; }));
  cache.clear();
  await cache.read("module", async () => ({ branch: "new" }));
  finish({ branch: "old" });
  await old;
  expect(cache.get("module")).toEqual({ branch: "new" });
});
