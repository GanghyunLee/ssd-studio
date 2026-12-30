import type { SsdObservation, SsdRule, SsdTraceEntry } from "../../api";

export const MIB = 1024 ** 2;

export function originalSerial(rules: SsdRule[] | null) {
  const identify = rules?.find((r) => r?.opcode === 6 && r.nsid === 0 && r.status === 0 &&
    Array.isArray(r.cdw) && r.cdw[0] === 1 && r.cdw.slice(1).every((v) => v === 0));
  if (typeof identify?.data !== "string") return "SSD-STUDIO-FROZEN";
  const hex = identify.data.slice(8, 48);
  if (!/^[0-9a-f]{40}$/i.test(hex)) return "";
  return hex.replace(/../g, (byte) => String.fromCharCode(parseInt(byte, 16))).replace(/[^ -~]/g, "").trimEnd();
}

export function parseJson(text: string) {
  try {
    return JSON.parse(text);
  } catch {
    throw new Error("JSON 형식을 확인하세요. 키와 문자열은 큰따옴표로 감싸세요.");
  }
}

export function traceData(text: string): { entries: SsdTraceEntry[]; observations: SsdObservation[]; dropped: number; missed: number } {
  const source = text.trim();
  const parsed = source.startsWith("[") || /"entries"\s*:/.test(source)
    ? parseJson(source) : source.split(/\r?\n/).filter((line) => line.trim()).map(parseJson);
  const entries = Array.isArray(parsed) ? parsed : parsed?.entries;
  const observations = parsed?.observations ?? [];
  const { dropped = 0, missed = 0 } = parsed ?? {};
  if (![dropped, missed].every((n) => Number.isSafeInteger(n) && n >= 0)) {
    throw new Error("dropped와 missed는 0 이상의 정수여야 합니다.");
  }
  if (!Array.isArray(observations) || observations.length > 16384 || !observations.every((o) =>
    o && [o.opcode, o.nsid, o.count, o.status, o.result].every(Number.isSafeInteger) &&
    Array.isArray(o.cdw) && o.cdw.length === 6 && o.cdw.every(Number.isSafeInteger))) {
    throw new Error("관찰 전용 명령의 형식과 개수를 확인하세요.");
  }
  if (!Array.isArray(entries) || (!entries.length && !observations.length) || entries.length + observations.length > 16384) {
    throw new Error("한 장치에서 수집한 명령 기록 1~16,384개를 입력하세요.");
  }
  let total = 0;
  for (const entry of entries) {
    if (typeof entry?.buffer !== "string") throw new Error("각 명령의 buffer를 확인하세요.");
    total += entry.buffer.length;
    if (entry.buffer.length > 2 * MIB || total > 2 * 32 * MIB) {
      throw new Error("명령당 버퍼는 1 MiB 이하, 기록 전체는 32 MiB 이하여야 합니다.");
    }
  }
  return { entries, observations, dropped, missed };
}

export function ruleDraft(rules: SsdRule[] | string) {
  const hasRules = typeof rules === "string" ? !!rules.trim() : !!rules.length;
  let draft: SsdRule[] | null;
  try {
    const parsed = typeof rules === "string" ? (hasRules ? JSON.parse(rules) : []) : rules;
    draft = Array.isArray(parsed) ? parsed : null;
  } catch {
    draft = null;
  }
  const hasVendor = draft?.some((r) => Number.isInteger(r?.opcode) && r.opcode >= 192);
  return { draft, hasRules, hasVendor, placeholder: originalSerial(draft) };
}

// Avoid serializing a full 64 MiB profile just to change its name.
export function ruleText(rules: SsdRule[] | string, showLarge: boolean) {
  if (typeof rules === "string") return rules;
  if (!showLarge) {
    if (rules.length > 1024) return null;
    let size = 0;
    for (const rule of rules) {
      if (typeof rule?.payload === "string") size += rule.payload.length;
      if (typeof rule?.data === "string") size += rule.data.length;
      if (size > MIB) return null;
    }
  }
  return JSON.stringify(rules, null, 2);
}
