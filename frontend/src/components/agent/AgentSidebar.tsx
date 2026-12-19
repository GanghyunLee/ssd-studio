import { Bot, FolderOpen, Settings, ShieldQuestion } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { AgentProvider, AgentProviderCatalog, Workspace } from "../../api";
import {
  useAgentActivity,
  useReportAgentActivity,
  type AgentActivity,
  type AgentPanelActivity,
} from "../../state/agentActivity";
import { useAgentProviders } from "../../state/catalog";
import { isWorkspaceGone, useProjects } from "../../state/projects";
import { useSelection } from "../../state/selection";
import { parseStringRecord, usePersistentState } from "../../state/storage";
import { useShell } from "../layout/shellContext";
import { workspaceLabel } from "../projects/workspaceLabel";
import { Button } from "../ui/Button";
import { EmptyState, InlineError } from "../ui/Feedback";
import { MenuButton } from "../ui/Menu";
import { LoadingBlock } from "../ui/Spinner";
import { AgentChat } from "./AgentChat";
import type { PlanViewHost } from "./AgentPlanView";

/**
 * Chat panels kept mounted, the visible one included. Beyond this the least recently shown idle
 * panel goes first. The visible panel and busy ones (a run in progress or waiting for the user)
 * are never let go, so the count can exceed this while they are busy.
 */
export const MAX_KEPT_PANELS = 4;

/** The provider to use: the remembered one when still available, else the first available. */
export function pickProvider(providers: AgentProvider[], remembered: string | undefined): AgentProvider | null {
  const available = providers.filter((provider) => provider.available);
  return available.find((provider) => provider.id === remembered) ?? available[0] ?? null;
}

export function sessionKey(workspaceId: string, providerId: string): string {
  return `${workspaceId}/${providerId}`;
}

interface Panel {
  key: string;
  projectId: string;
  /** As last seen; the current listing wins when it has the workspace. */
  workspace: Workspace;
  provider: AgentProvider;
}

/**
 * The panels to keep: without those whose workspace is confirmed gone, and with the least
 * recently shown idle ones let go beyond `MAX_KEPT_PANELS`. Returns `panels` itself when unchanged.
 */
export function prunePanels<T extends { key: string }>(
  panels: T[],
  {
    activeKey,
    isGone,
    isBusy,
    lastShown,
    max = MAX_KEPT_PANELS,
  }: {
    activeKey: string | null;
    isGone: (panel: T) => boolean;
    isBusy: (key: string) => boolean;
    lastShown: (key: string) => number;
    max?: number;
  },
): T[] {
  let next = panels.filter((panel) => panel.key === activeKey || !isGone(panel));
  if (next.length > max) {
    const evictable = next
      .filter((panel) => panel.key !== activeKey && !isBusy(panel.key))
      .sort((a, b) => lastShown(a.key) - lastShown(b.key));
    const evicted = new Set(evictable.slice(0, next.length - max).map((panel) => panel.key));
    next = next.filter((panel) => !evicted.has(panel.key));
  }
  return next.length === panels.length ? panels : next;
}

export function AgentSidebar({ hidden, planHost }: { hidden: boolean; planHost?: PlanViewHost | null }) {
  const { activeWorkspace, activeProject, activeTerminal, dispatch } = useSelection();
  const { projects, workspaces } = useProjects();
  const providers = useAgentProviders();
  const activity = useAgentActivity();
  const reportActivity = useReportAgentActivity();
  const { openSettings } = useShell();
  const selectId = useId();
  const titleRef = useRef<HTMLHeadingElement>(null);
  const [providerByWorkspace, setProviderByWorkspace] = usePersistentState("agent.provider", {}, parseStringRecord);
  const [sessions, setSessions] = usePersistentState("agent.sessions", {}, parseStringRecord);

  const workspaceId = activeWorkspace?.id;
  const catalog = providers.data;
  const provider =
    catalog && workspaceId ? pickProvider(catalog.providers, providerByWorkspace[workspaceId]) : null;
  const activeKey = workspaceId && provider ? sessionKey(workspaceId, provider.id) : null;

  // Every visited (workspace, provider) keeps its chat mounted, hidden while another is shown:
  // unmounting a chat cancels its run and drops its pending approval requests. First-visit order
  // (not recency), so a shown panel is never moved in the DOM.
  const [panels, setPanels] = useState<Panel[]>([]);
  if (activeKey && activeWorkspace && provider && !panels.some((panel) => panel.key === activeKey)) {
    setPanels([...panels, { key: activeKey, projectId: activeWorkspace.project_id, workspace: activeWorkspace, provider }]);
  }

  const shownAt = useRef(new Map<string, number>());
  useEffect(() => {
    if (activeKey) shownAt.current.set(activeKey, performance.now());
  }, [activeKey]);

  // A panel goes only when its workspace is really gone (worktree removed, project unregistered),
  // never because a list failed to load, or to make room while it is busy.
  useEffect(() => {
    setPanels((previous) =>
      prunePanels(previous, {
        activeKey,
        isGone: (panel) => isWorkspaceGone(projects, workspaces, panel.projectId, panel.workspace.id),
        isBusy: (key) => activity.has(key),
        lastShown: (key) => shownAt.current.get(key) ?? 0,
      }),
    );
  }, [activeKey, activity, projects, workspaces]);

  const sessionHandlers = useRef(new Map<string, (sessionId: string | null) => void>());
  const sessionHandler = (key: string) => {
    let handler = sessionHandlers.current.get(key);
    if (!handler) {
      handler = (sessionId) =>
        setSessions((previous) => {
          const next = { ...previous };
          if (sessionId) next[key] = sessionId;
          else delete next[key];
          return next;
        });
      sessionHandlers.current.set(key, handler);
    }
    return handler;
  };

  const activityHandlers = useRef(new Map<string, (activity: AgentActivity) => void>());
  const activityHandler = (panel: Panel) => {
    let handler = activityHandlers.current.get(panel.key);
    if (!handler) {
      handler = (next) =>
        reportActivity(panel.key, { ...next, workspaceId: panel.workspace.id, providerId: panel.provider.id });
      activityHandlers.current.set(panel.key, handler);
    }
    return handler;
  };

  const currentWorkspace = (panel: Panel): Workspace =>
    panel.key === activeKey && activeWorkspace
      ? activeWorkspace
      : (workspaces[panel.projectId]?.data?.find((workspace) => workspace.id === panel.workspace.id) ?? panel.workspace);
  const currentProvider = (panel: Panel): AgentProvider =>
    catalog?.providers.find((item) => item.id === panel.provider.id) ?? panel.provider;

  const showPanel = useCallback(
    (panel: Panel) => {
      dispatch({ type: "selectWorkspace", projectId: panel.projectId, workspaceId: panel.workspace.id });
      setProviderByWorkspace((previous) => ({ ...previous, [panel.workspace.id]: panel.provider.id }));
    },
    [dispatch, setProviderByWorkspace],
  );

  let placeholder = null;
  if (!activeWorkspace || !activeProject) {
    placeholder = (
      <EmptyState
        icon={<FolderOpen size={18} aria-hidden />}
        title="Workspace를 선택하세요"
        description="에이전트는 선택한 Workspace의 폴더와 터미널에서 작업합니다. 왼쪽에서 프로젝트를 등록하거나 Workspace를 선택하세요."
      />
    );
  } else if (providers.status === "loading" && !providers.data) {
    placeholder = <LoadingBlock>Provider를 확인하는 중…</LoadingBlock>;
  } else if (!catalog) {
    placeholder = <InlineError title="Provider 목록을 불러오지 못했습니다" error={providers.error} onRetry={providers.reload} />;
  } else if (!provider) {
    placeholder = <NoProvider catalog={catalog} onOpenSettings={() => openSettings("providers")} onReload={providers.reload} />;
  }

  const background = panels.flatMap((panel) => {
    const busy = activity.get(panel.key);
    return busy && panel.key !== activeKey ? [{ panel, busy }] : [];
  });

  return (
    <aside className="ss-agent" aria-label="에이전트" hidden={hidden}>
      <div className="ss-agent__bar">
        <Bot size={15} aria-hidden className="ss-agent__bar-icon" />
        <h2 ref={titleRef} className="ss-agent__title" tabIndex={-1}>에이전트</h2>
        {background.length > 0 && (
          <BackgroundWork
            items={background.map(({ panel, busy }) => ({
              panel,
              busy,
              label: panelLabel(currentWorkspace(panel), projects.data, currentProvider(panel)),
            }))}
            onShow={showPanel}
          />
        )}
        {activeWorkspace && catalog && provider && (
          <>
            <label htmlFor={selectId} className="ss-visually-hidden">
              Provider
            </label>
            <select
              id={selectId}
              className="ss-select ss-agent__provider"
              value={provider.id}
              onChange={(event) =>
                setProviderByWorkspace((previous) => ({ ...previous, [activeWorkspace.id]: event.target.value }))
              }
            >
              {catalog.providers.map((item) => {
                const busy = activity.get(sessionKey(activeWorkspace.id, item.id));
                const state = busy ? (busy.awaitingUser ? " · 응답 대기" : " · 실행 중") : "";
                return (
                  <option key={item.id} value={item.id} disabled={!item.available}>
                    {item.available ? `${item.label}${state}` : `${item.label} — 사용 불가${item.reason ? `: ${item.reason}` : ""}`}
                  </option>
                );
              })}
            </select>
          </>
        )}
      </div>
      {activeWorkspace && (
        <p className="ss-agent__scope" title={activeWorkspace.path}>
          <span className="ss-truncate">
            {activeProject?.name} · {workspaceLabel(activeWorkspace)}
          </span>
        </p>
      )}
      <div className="ss-agent__body">
        {placeholder}
        {panels.map((panel) => {
          const shown = panel.key === activeKey && placeholder === null;
          return (
            <div key={panel.key} className="ss-agent__panel" hidden={!shown}>
              <AgentChat
                workspace={currentWorkspace(panel)}
                provider={currentProvider(panel)}
                active={shown}
                sessionId={sessions[panel.key]}
                onSessionChange={sessionHandler(panel.key)}
                onActivity={activityHandler(panel)}
                activeTerminal={shown ? activeTerminal : null}
                planHost={planHost}
                agentTitleRef={titleRef}
              />
            </div>
          );
        })}
      </div>
    </aside>
  );
}

function panelLabel(workspace: Workspace, projects: { id: string; name: string }[] | undefined, provider: AgentProvider) {
  const project = projects?.find((item) => item.id === workspace.project_id);
  return {
    place: `${project ? `${project.name} · ` : ""}${workspaceLabel(workspace)}`,
    provider: provider.label,
  };
}

interface BackgroundItem {
  panel: Panel;
  busy: AgentPanelActivity;
  label: { place: string; provider: string };
}

/** Header badge for hidden panels whose run goes on or waits for the user; opens one. */
function BackgroundWork({ items, onShow }: { items: BackgroundItem[]; onShow: (panel: Panel) => void }) {
  const waiting = items.filter((item) => item.busy.awaitingUser).length;
  const label = `다른 에이전트 작업 ${items.length}개${waiting > 0 ? ` · 응답 대기 ${waiting}개` : ""}`;
  return (
    <MenuButton
      label={label}
      className={`ss-agent__background${waiting > 0 ? " ss-agent__background--approval" : ""}`}
      align="end"
      sections={[
        {
          id: "background",
          label: "다른 패널에서 진행 중",
          items: items.map(({ panel, busy, label: itemLabel }) => ({
            id: panel.key,
            label: itemLabel.place,
            description: `${itemLabel.provider} · ${busy.awaitingUser ? "승인이나 답변을 기다리는 중" : "실행 중"}`,
            icon: busy.awaitingUser ? <ShieldQuestion size={14} aria-hidden /> : <Bot size={14} aria-hidden />,
            onSelect: () => onShow(panel),
          })),
        },
      ]}
    >
      <span className="ss-agent__background-dot" aria-hidden />
      <span aria-hidden>{waiting > 0 ? `응답 대기 ${waiting}` : `진행 중 ${items.length}`}</span>
    </MenuButton>
  );
}

function NoProvider({
  catalog,
  onOpenSettings,
  onReload,
}: {
  catalog: AgentProviderCatalog;
  onOpenSettings: () => void;
  onReload: () => void;
}) {
  const { providers } = catalog;
  return (
    <EmptyState
      icon={<Bot size={18} aria-hidden />}
      title="사용할 수 있는 Provider가 없습니다"
      description={
        <>
          <p>
            아래 파일에서 Provider를 설정하세요. 저장하면 다시 확인할 때 반영됩니다. Claude는 Claude Code
            CLI가 설치되어 있어야 합니다.
          </p>
          <p>
            <code className="ss-inline-code ss-agent__config-path">{catalog.config_path}</code>
          </p>
          {catalog.error && <p className="ss-agent__config-error">설정 파일 오류: {catalog.error}</p>}
          {providers.length > 0 && (
            <ul className="ss-agent__reasons">
              {providers.map((provider) => (
                <li key={provider.id}>
                  <strong>{provider.label}</strong>
                  <span>{provider.reason || "사용할 수 없음"}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      }
    >
      <Button size="sm" variant="secondary" icon={<Settings size={13} aria-hidden />} onClick={onOpenSettings}>
        Provider 상태
      </Button>
      <Button size="sm" variant="ghost" onClick={onReload}>
        다시 확인
      </Button>
    </EmptyState>
  );
}
