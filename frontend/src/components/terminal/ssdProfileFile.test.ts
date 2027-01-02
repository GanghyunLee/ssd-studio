import { afterEach, expect, it, vi } from "vitest";
import type { SsdProfile } from "../../api/types";
import { canPickProfilePath, readProfileFile, saveProfileFile } from "./ssdProfileFile";

const profile: SsdProfile = {
  id: "database-id",
  revision: "database-revision",
  name: "CON. 테스트",
  serial: "SN1",
  rules: [{
    opcode: 2, nsid: 1, cdw: [2, 0, 0, 0, 0, 0], offset: 0, length: 4,
    payload: "", status: 0, data: "00000000", source: "captured", state: 1,
    next_state: 2, smart_base: "00000000", result: 42,
  }],
};

afterEach(() => vi.unstubAllGlobals());

it("round-trips the portable fields and sanitizes the suggested filename", async () => {
  const write = vi.fn(async (data: Blob) => {
    const contents = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = () => reject(reader.error);
      reader.readAsText(data);
    });
    expect(JSON.parse(contents)).toEqual({
      format: "ssd-studio-profile", version: 1, name: profile.name, serial: profile.serial, rules: profile.rules,
    });
    const file = new File([contents], "profile.ssd.json");
    Object.defineProperty(file, "text", { value: async () => contents });
    expect(await readProfileFile(file)).toEqual({ name: profile.name, serial: profile.serial, rules: profile.rules });
  });
  const close = vi.fn();
  const picker = vi.fn(async () => ({ createWritable: async () => ({ write, close }) }));
  vi.stubGlobal("showSaveFilePicker", picker);

  expect(canPickProfilePath()).toBe(true);
  await saveProfileFile(profile);
  expect(picker).toHaveBeenCalledWith(expect.objectContaining({ suggestedName: "_CON. 테스트.ssd.json" }));
  expect(write).toHaveBeenCalledOnce();
  expect(close).toHaveBeenCalledOnce();
});

it("rejects an oversized file before reading it", async () => {
  const file = new File([], "large.ssd.json");
  const read = vi.fn();
  Object.defineProperties(file, { size: { value: 160 * 1024 * 1024 + 1 }, text: { value: read } });

  await expect(readProfileFile(file)).rejects.toThrow("160 MiB");
  expect(read).not.toHaveBeenCalled();
});

it.each([
  ["{", "JSON"],
  ['{"version":1}', "형식"],
  ['{"format":"ssd-studio-profile","version":2}', "버전"],
])("rejects an invalid document %s", async (contents, error) => {
  const file = new File([contents], "profile.ssd.json");
  Object.defineProperty(file, "text", { value: async () => contents });
  await expect(readProfileFile(file)).rejects.toThrow(error);
});

it("aborts a failed write and returns the original error", async () => {
  const error = new Error("write failed");
  const abort = vi.fn().mockRejectedValue(new Error("abort failed"));
  const close = vi.fn();
  const write = vi.fn().mockRejectedValue(error);
  vi.stubGlobal("showSaveFilePicker", async () => ({ createWritable: async () => ({ write, close, abort }) }));

  await expect(saveProfileFile(profile)).rejects.toBe(error);
  expect(abort).toHaveBeenCalledOnce();
  expect(close).not.toHaveBeenCalled();
});
