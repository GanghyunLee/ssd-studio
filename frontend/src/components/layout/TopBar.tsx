import { ChevronRight, GitBranch, PanelLeft, PanelRight, Unplug } from "lucide-react";
import type { KeyboardEvent, ReactNode, Ref } from "react";
import { useEventsConnection } from "../../state/events";
import { useSelection } from "../../state/selection";
import { IconButton } from "../ui/Button";
import { Badge } from "../ui/Feedback";
import { EnvironmentBadge } from "../terminal/environment";
import { workspaceLabel } from "../projects/workspaceLabel";
import { BrandMark } from "./BrandMark";

export type StudioTab = "ssd" | "excel";

const studios = [
  { id: "ssd", label: "SSD Studio" },
  { id: "excel", label: "Excel Studio" },
] as const;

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

  function onStudioKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
    let next: StudioTab;
    switch (event.key) {
      case "ArrowLeft":
      case "ArrowRight":
        next = studio === "ssd" ? "excel" : "ssd";
        break;
      case "Home":
        next = "ssd";
        break;
      case "End":
        next = "excel";
        break;
      default:
        return;
    }
    event.preventDefault();
    onSelectStudio(next);
    event.currentTarget.ownerDocument.getElementById(`ss-studio-tab-${next}`)?.focus();
  }

  return (
    <header className="ss-topbar">
      <div className="ss-topbar__brand">
        <BrandMark />
        <div className="ss-studio-tabs" role="tablist" aria-label="스튜디오">
          {studios.map(({ id, label }) => (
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
              {label}
              {id === "excel" && <>{" "}<span className="ss-studio-tabs__experimental">실험 중</span></>}
            </button>
          ))}
        </div>
      </div>
      <IconButton
        label={leftCollapsed ? "프로젝트 패널 열기" : "프로젝트 패널 닫기"}
        icon={<PanelLeft size={16} aria-hidden />}
        aria-pressed={!leftCollapsed}
        onClick={onToggleLeft}
      />
      <nav className="ss-breadcrumb" aria-label="현재 위치">
        {activeProject && activeWorkspace ? (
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
        ) : (
          <span className="ss-breadcrumb__empty">Workspace를 선택하세요</span>
        )}
      </nav>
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
