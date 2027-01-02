import type { SsdProfile } from "../../api/types";

const format = "ssd-studio-profile";
const version = 1;
const maxFileSize = 160 * 1024 * 1024;

interface ProfileSaveWindow extends Window {
  showSaveFilePicker?: (options: {
    suggestedName: string;
    types: { description: string; accept: Record<string, string[]> }[];
  }) => Promise<{ createWritable: () => Promise<{
    write: (data: Blob) => Promise<void>;
    close: () => Promise<void>;
    abort: () => Promise<void>;
  }> }>;
}

export function canPickProfilePath(): boolean {
  return typeof (window as ProfileSaveWindow).showSaveFilePicker === "function";
}

export async function readProfileFile(file: File): Promise<Pick<SsdProfile, "name" | "serial" | "rules">> {
  if (file.size > maxFileSize) {
    throw new Error("SSD 프로파일 파일은 160 MiB 이하여야 합니다.");
  }
  const contents = await file.text();
  let document;
  try {
    document = JSON.parse(contents);
  } catch {
    throw new Error("SSD 프로파일 파일의 JSON을 읽을 수 없습니다.");
  }
  if (document?.format !== format) {
    throw new Error("SSD Studio 프로파일 파일 형식이 아닙니다.");
  }
  if (document.version !== version) {
    throw new Error("지원하지 않는 SSD 프로파일 파일 버전입니다.");
  }
  const { name, serial, rules } = document;
  if (typeof name !== "string" || (serial != null && typeof serial !== "string") || !Array.isArray(rules)) {
    throw new Error("SSD 프로파일 파일의 이름, 일련번호 또는 규칙 형식이 잘못되었습니다.");
  }
  return { name, serial: serial ?? null, rules };
}

export async function saveProfileFile(profile: SsdProfile): Promise<void> {
  const { name, serial, rules } = profile;
  const safeName = Array.from(name.replace(/[<>:"/\\|?*\p{Cc}\p{Cf}]/gu, "_")).slice(0, 64)
    .join("").replace(/^[.\s]+|[.\s]+$/g, "");
  const reserved = /^(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\.|$)/i;
  const suggestedName = `${reserved.test(safeName) ? "_" : ""}${safeName || "ssd-profile"}.ssd.json`;
  const content = new Blob([JSON.stringify({ format, version, name, serial: serial ?? null, rules })],
    { type: "application/json;charset=utf-8" });

  const host: ProfileSaveWindow = window;
  if (host.showSaveFilePicker) {
    const handle = await host.showSaveFilePicker({ suggestedName,
      types: [{ description: "SSD Studio 프로파일", accept: { "application/json": [".ssd.json"] } }] });
    const file = await handle.createWritable();
    try {
      await file.write(content);
      await file.close();
    } catch (error) {
      await file.abort().catch(() => undefined);
      throw error;
    }
    return;
  }

  const url = URL.createObjectURL(content);
  const link = document.createElement("a");
  link.href = url;
  link.download = suggestedName;
  document.body.append(link);
  try {
    link.click();
  } finally {
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}
