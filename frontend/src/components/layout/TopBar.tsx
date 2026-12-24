import { NetworkSettingsButton } from "@agent-loom/chat-ui";
import { ChevronRight, Database, FileSpreadsheet, GitBranch, PanelLeft, PanelRight, Unplug } from "lucide-react";
import type { KeyboardEvent, ReactNode, Ref } from "react";
import { useEventsConnection } from "../../state/events";
import { usePreferences } from "../../state/preferences";
import { useSelection } from "../../state/selection";
import { useStudioDeps } from "../../state/StudioContext";
import { IconButton } from "../ui/Button";
import { Badge } from "../ui/Feedback";
import { EnvironmentBadge } from "../terminal/environment";
import { workspaceLabel } from "../projects/workspaceLabel";
import { BrandMark } from "./BrandMark";

const studios = [
  { id: "ssd", label: "SSD Studio", icon: <BrandMark size={17} /> },
  { id: "db", label: "DB Studio", icon: <Database size={14} aria-hidden /> },
  { id: "excel", label: "Excel Studio", icon: <FileSpreadsheet size={14} aria-hidden /> },
] as const;

export type StudioTab = (typeof studios)[number]["id"];

export interface TopBarProps {
  studio: StudioTab;
  onSelectStudio: (studio: StudioTab) => void;
  leftCollapsed: boolean;
  rightCollapsed: boolean;
  rightPanelLabel?: string;
  onToggleLeft: () => void;
  onToggleRight: () => void;
  agentToggleRef?: Ref<HTMLButtonElement>;
  workspaceAction?: ReactNode;
  updateAction?: ReactNode;
}

export function TopBar({
  studio, onSelectStudio,
  leftCollapsed, rightCollapsed, rightPanelLabel = "에이전트", onToggleLeft, onToggleRight, agentToggleRef, workspaceAction, updateAction,
}: TopBarProps) {
  const { activeProject, activeWorkspace, activeTerminal } = useSelection();
  const events = useEventsConnection();
  const { fetch } = useStudioDeps();
  const { resolvedTheme } = usePreferences();

  function onStudioKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
    const index = studios.findIndex(({ id }) => id === studio);
    let next: number;
    switch (event.key) {
      case "ArrowLeft":
        next = (index + studios.length - 1) % studios.length;
        break;
      case "ArrowRight":
        next = (index + 1) % studios.length;
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = studios.length - 1;
        break;
      default:
        return;
    }
    event.preventDefault();
    onSelectStudio(studios[next]!.id);
  }

  return (
    <header className="ss-topbar">
      <div className="ss-studio-tabs" role="tablist" aria-label="스튜디오">
        {studios.map(({ id, label, icon }) => (
          <button
            key={id}
            type="button"
            role="tab"
            id={`ss-studio-tab-${id}`}
            aria-controls={`ss-studio-panel-${id}`}
            aria-selected={studio === id}
            tabIndex={studio === id ? 0 : -1}
            onClick={() => onSelectStudio(id)}
            onKeyDown={onStudioKeyDown}
          >
            {icon}
            {label}
            {id === "excel" && <>{" "}<span className="ss-studio-tabs__experimental">실험 중</span></>}
          </button>
        ))}
      </div>
      <IconButton
        label={leftCollapsed ? "프로젝트 패널 열기" : "프로젝트 패널 닫기"}
        icon={<PanelLeft size={16} aria-hidden />}
        aria-pressed={!leftCollapsed}
        onClick={onToggleLeft}
      />
      {activeProject && activeWorkspace ? (
        <nav className="ss-breadcrumb" aria-label="현재 위치">
          <ol>
            <li className="ss-breadcrumb__project ss-truncate" title={activeProject.path}>
              {activeProject.name}
            </li>
            <li aria-hidden className="ss-breadcrumb__sep">
              <ChevronRight size={14} />
            </li>
            <li className="ss-breadcrumb__workspace" title={activeWorkspace.path} aria-current="page">
              <GitBranch size={13} aria-hidden />
              <span className="ss-truncate">{workspaceLabel(activeWorkspace)}</span>
              {activeWorkspace.kind === "worktree" && <span className="ss-breadcrumb__kind">worktree</span>}
            </li>
          </ol>
        </nav>
      ) : studio !== "db" && (
        <nav className="ss-breadcrumb" aria-label="현재 위치">
          <span className="ss-breadcrumb__empty">Workspace를 선택하세요</span>
        </nav>
      )}
      {workspaceAction}
      <div className="ss-topbar__spacer" />
      {updateAction}
      {events.disconnected && (
        <button
          type="button"
          className="ss-topbar__offline"
          onClick={events.retryNow}
          title="서버와의 실시간 연결이 끊겼습니다. 클릭하면 바로 다시 연결합니다."
        >
          <Unplug size={13} aria-hidden />
          서버 연결 끊김 · 재연결 중
        </button>
      )}
      {studio === "ssd" && <div className="ss-target" aria-label="활성 터미널의 실행 대상">
        <span className="ss-target__label">터미널 환경</span>
        {activeTerminal ? (
          <>
            {activeTerminal.vm_id != null ? (
              <Badge title={activeTerminal.environment.label}>VM 시리얼 콘솔</Badge>
            ) : <EnvironmentBadge environment={activeTerminal.environment} />}
            {activeTerminal.controller === "agent" && (
              <span className="ss-target__agent" title="에이전트가 이 터미널에서 명령을 실행 중입니다">
                에이전트 실행 중
              </span>
            )}
          </>
        ) : (
          <span className="ss-target__none">활성 터미널 없음</span>
        )}
      </div>}
      <NetworkSettingsButton fetch={fetch} theme={resolvedTheme} restartTarget="앱" />
      <IconButton
        label={`${rightPanelLabel} 패널 ${rightCollapsed ? "열기" : "닫기"}`}
        ref={agentToggleRef}
        icon={<PanelRight size={16} aria-hidden />}
        aria-pressed={!rightCollapsed}
        onClick={onToggleRight}
      />
    </header>
  );
}
