import { Bot, Files } from "lucide-react";
import type { KeyboardEvent, ReactNode } from "react";
import { useAgentActivity } from "../../state/agentActivity";

export type RightSidebarTab = "agent" | "files";

const tabs = [
  { id: "agent", label: "에이전트", Icon: Bot },
  { id: "files", label: "파일", Icon: Files },
] as const;

export function rightSidebarTabId(tab: RightSidebarTab): string {
  return `ss-right-tab-${tab}`;
}

export function RightSidebar({ hidden, filesOnly, tab, onSelect, agent, files }: {
  hidden: boolean;
  filesOnly: boolean;
  tab: RightSidebarTab;
  onSelect: (tab: RightSidebarTab) => void;
  agent: ReactNode;
  files: ReactNode;
}) {
  const activity = useAgentActivity();
  const awaiting = tab === "files" && [...activity.values()].some(({ status }) => status === "awaiting_user");

  function onKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
    if (filesOnly) return;
    let next: RightSidebarTab;
    switch (event.key) {
      case "ArrowLeft":
      case "ArrowRight":
        next = tab === "agent" ? "files" : "agent";
        break;
      case "Home":
        next = "agent";
        break;
      case "End":
        next = "files";
        break;
      default:
        return;
    }
    event.preventDefault();
    onSelect(next);
    event.currentTarget.ownerDocument.getElementById(rightSidebarTabId(next))?.focus();
  }

  return (
    <div className="ss-right-sidebar" hidden={hidden}>
      <div className="ss-right-sidebar__tabs" role="tablist" aria-label="오른쪽 패널">
        {tabs.map(({ id, label, Icon }) => filesOnly && id === "agent" ? null : (
          <button
            key={id}
            type="button"
            role="tab"
            id={rightSidebarTabId(id)}
            aria-controls={`ss-right-panel-${id}`}
            aria-selected={tab === id}
            aria-description={id === "agent" && awaiting ? "응답 대기 중인 작업이 있습니다" : undefined}
            tabIndex={tab === id ? 0 : -1}
            onClick={tab === id ? undefined : () => onSelect(id)}
            onKeyDown={onKeyDown}
          >
            <Icon size={15} aria-hidden />
            {label}
            {id === "agent" && awaiting && <span className="ss-right-sidebar__attention" aria-hidden />}
          </button>
        ))}
      </div>
      <div id="ss-right-panel-agent" className="ss-right-sidebar__body" role="tabpanel"
        aria-labelledby={rightSidebarTabId("agent")} hidden={tab !== "agent"}>
        {agent}
      </div>
      <div id="ss-right-panel-files" className="ss-right-sidebar__body" role="tabpanel"
        aria-labelledby={rightSidebarTabId("files")} hidden={tab !== "files"} tabIndex={0}>
        {files}
      </div>
    </div>
  );
}
