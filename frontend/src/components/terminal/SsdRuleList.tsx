import { useId } from "react";
import type { SsdRule } from "../../api";
import { SsdPager } from "./SsdPager";

const PAGE_SIZE = 32;
const LOGS: Record<number, string> = { 2: "SMART/Health", 3: "Firmware Slot" };

function operation({ opcode, cdw }: SsdRule) {
  if (opcode === 2) {
    const lid = cdw[0] & 255;
    return `${LOGS[lid] ?? "Get Log Page"} · LID ${lid} · RAE=${(cdw[0] >> 15) & 1}`;
  }
  if (opcode === 6) return cdw[0] === 1 ? "Identify Controller" : `Identify · CNS ${cdw[0] & 255}`;
  if (opcode === 129) return "Security Send";
  if (opcode === 130) return "Security Receive";
  return `Vendor 0x${opcode.toString(16)}`;
}

export function SsdRuleList({ rules, selected, disabled, onSelect }: {
  rules: SsdRule[]; selected: number; disabled: boolean; onSelect: (index: number) => void;
}) {
  const name = useId();
  const start = Math.floor(selected / PAGE_SIZE) * PAGE_SIZE;
  return <>
    <SsdPager label="규칙" count={rules.length} start={start} size={PAGE_SIZE} disabled={disabled} onChange={onSelect} />
    <div key={start} className="ss-ssd-rules" role="radiogroup" aria-label="저장된 규칙">
      <div className="ss-ssd-rules__row" aria-hidden>
        <span>규칙</span><span>NVMe 명령</span><span>NSID</span><span>위치 (B)</span><span>길이 (B)</span><span>상태</span><span>출처</span>
      </div>
      {rules.slice(start, start + PAGE_SIZE).map((rule, offset) => {
        const index = start + offset;
        const command = operation(rule);
        const source = rule.source === "captured" ? "장치 수집" : "직접 정의";
        return <label className="ss-ssd-rules__row" key={index}>
          <span><input type="radio" name={name} checked={selected === index} disabled={disabled}
            aria-label={`규칙 ${index + 1} · ${command} · NSID ${rule.nsid} · 위치 ${rule.offset}바이트 · 길이 ${rule.length}바이트 · 상태 ${rule.status} · ${source}`}
            onChange={() => onSelect(index)} />{index + 1}</span>
          <span>{command}</span>
          <span>{rule.nsid}</span>
          <span>{rule.offset}</span>
          <span>{rule.length}</span>
          <span>{rule.status}</span>
          <span>{source}</span>
        </label>;
      })}
    </div>
  </>;
}
