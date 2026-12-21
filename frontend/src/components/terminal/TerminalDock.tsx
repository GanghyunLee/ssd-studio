import { Cpu, HardDrive, Snowflake } from "lucide-react";
import { useState, type ReactNode } from "react";
import { useBootstrap } from "../../state/catalog";
import { Badge } from "../ui/Feedback";
import { VmDock } from "./VmDock";

const TOOLS = [
  { id: "disks", label: "허용 디스크", Icon: HardDrive },
  { id: "profiles", label: "SSD 프로파일", Icon: Snowflake },
  { id: "vm", label: "가상 머신", Icon: Cpu },
] as const;

export function TerminalDock({
  disks,
  guestSerial,
  covered,
  onOpenVmConsole,
}: {
  disks?: ReactNode;
  guestSerial?: boolean;
  covered: boolean;
  onOpenVmConsole: (targetId: string, vmId: string) => Promise<void>;
}) {
  const { features } = useBootstrap();
  const [active, setActive] = useState<(typeof TOOLS)[number]["id"]>("disks");
  const [vmOpened, setVmOpened] = useState(false);

  return (
    <section className="ss-terminal-dock" aria-label="터미널 도크">
      <div className="ss-terminal-dock__tools" role="group" aria-label="도크 도구">
        {TOOLS.map((tool) => (
          <button key={tool.id} type="button" aria-pressed={active === tool.id} onClick={() => {
            setActive(tool.id);
            if (tool.id === "vm") setVmOpened(true);
          }}>
            <tool.Icon size={15} aria-hidden />
            {tool.label}
            {tool.id === "profiles" && <Badge tone="subtle">예정</Badge>}
            {tool.id === "vm" && !features.vm && <Badge tone="subtle">미구현</Badge>}
          </button>
        ))}
      </div>
      <div className="ss-terminal-dock__body">
        {active === "disks" && (disks ?? (
          <p className="ss-terminal-dock__message">
            {guestSerial ? "게스트 시리얼 콘솔에서는 허용 디스크를 지정할 수 없습니다." : "셸 터미널을 열면 디스크를 조회하고 지정할 수 있습니다."}
          </p>
        ))}
        {active === "profiles" && (
          <p className="ss-terminal-dock__message">실제 SSD 응답 수집과 프로파일 관리는 로드맵 4단계입니다.</p>
        )}
        {active === "vm" && !features.vm && (
          <p className="ss-terminal-dock__message">이 빌드에서는 가상 머신을 사용할 수 없습니다.</p>
        )}
        {features.vm && vmOpened && (
          <VmDock active={active === "vm" && !covered} onOpenConsole={onOpenVmConsole} />
        )}
      </div>
    </section>
  );
}
