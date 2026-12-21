import { Cpu, HardDrive, Snowflake } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Badge } from "../ui/Feedback";

const TOOLS = [
  { id: "disks", label: "허용 디스크", Icon: HardDrive, note: null },
  { id: "profiles", label: "SSD 프로파일", Icon: Snowflake, note: "실제 SSD 응답 수집과 프로파일 관리는 로드맵 4단계입니다." },
  { id: "vm", label: "가상 머신", Icon: Cpu, note: "QEMU 가상 머신 관리와 Guest 터미널은 로드맵 5단계입니다." },
] as const;

export function TerminalDock({ disks }: { disks?: ReactNode }) {
  const [active, setActive] = useState<(typeof TOOLS)[number]>(TOOLS[0]);

  return (
    <section className="ss-terminal-dock" aria-label="터미널 도크">
      <div className="ss-terminal-dock__tools" role="group" aria-label="도크 도구">
        {TOOLS.map((tool) => (
          <button key={tool.id} type="button" aria-pressed={active.id === tool.id} onClick={() => setActive(tool)}>
            <tool.Icon size={15} aria-hidden />
            {tool.label}
            {tool.note && <Badge tone="subtle">예정</Badge>}
          </button>
        ))}
      </div>
      <div className="ss-terminal-dock__body">
        {active.note ? (
          <p className="ss-terminal-dock__message">{active.note}</p>
        ) : (
          disks ?? <p className="ss-terminal-dock__message">셸 터미널을 열면 디스크를 조회하고 지정할 수 있습니다.</p>
        )}
      </div>
    </section>
  );
}
