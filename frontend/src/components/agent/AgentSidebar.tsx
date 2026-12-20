import type {
  RuntimePickerFocus,
  RuntimeProviderGroup,
  RuntimeProviderSource,
  RuntimeProviderSwitch,
} from "@agent-loom/chat-ui";
import {
  Ban, Bot, ChevronDown, CircleCheck, CircleX, FolderOpen, GitBranchPlus, ListChecks, Settings, ShieldQuestion,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { AgentProvider, AgentProviderCatalog, Project, Workspace } from "../../api";
import {
  isBusy,
  useAgentActivity,
  useReportAgentActivity,
  type AgentActivity,
  type AgentActivitySnapshot,
} from "../../state/agentActivity";
import { useAgentProviders } from "../../state/catalog";
import { isWorkspaceGone, useProjects } from "../../state/projects";
import { useSelection } from "../../state/selection";
import { parseStringRecord, usePersistentState } from "../../state/storage";
import { useShell } from "../layout/shellContext";
import { basename } from "../paths";
import { workspaceLabel } from "../projects/workspaceLabel";
import { CreateWorktreeDialog } from "../projects/WorktreeDialogs";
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

/** Keep the user's choice when available. Default to Codex, then follow catalog order. */
export function pickProvider(providers: AgentProvider[], remembered: string | undefined): AgentProvider | null {
  const available = providers.filter((provider) => provider.available);
  return available.find((provider) => provider.id === remembered) ??
    available.find((provider) => provider.kind === "codex") ?? available[0] ?? null;
}

/**
 * The provider to keep showing while `providers.yaml` cannot be read (`catalog.error`): the list
 * then lacks that file's providers, which are not removed. Rather than falling back to another
 * provider, the one last shown in the workspace stays: from the list, or as its mounted panel last
 * saw it when missing. `null` (pick as usual) when the list is whole, the remembered provider is
 * usable, or nothing can stay.
 */
export function keptProvider(
  catalog: AgentProviderCatalog,
  panels: readonly { key: string; provider: AgentProvider }[],
  workspaceId: string,
  remembered: string | undefined,
  lastShown: string | undefined,
): AgentProvider | null {
  if (!catalog.error || !lastShown) return null;
  if (catalog.providers.some((provider) => provider.id === remembered && provider.available)) return null;
  const listed = catalog.providers.find((provider) => provider.id === lastShown);
  if (listed) return listed.available ? listed : null;
  return panels.find((panel) => panel.key === sessionKey(workspaceId, lastShown))?.provider ?? null;
}

export function sessionKey(workspaceId: string, providerId: string): string {
  return `${workspaceId}/${providerId}`;
}

/**
 * Tabs of the model picker's provider switch, by `kind`, in this order. A kind gets a tab only
 * when it has providers (no made-up entries, architecture.md §6), except Local LLM, which always
 * shows so it can point to where Local LLMs are added. Other kinds are left out (Settings lists them).
 */
const PROVIDER_TABS: readonly { kind: string; label: string; always?: boolean }[] = [
  { kind: "codex", label: "Codex" },
  { kind: "claude", label: "Claude" },
  { kind: "local", label: "Local LLM", always: true },
  { kind: "openai", label: "OpenAI 호환" },
];

/** The picker's provider tabs for one workspace: availability, reasons and panel activity. */
export function providerGroups(
  providers: readonly AgentProvider[],
  {
    workspaceId,
    activity,
    preferredByKind,
    onManageLocal,
  }: {
    workspaceId: string;
    activity: AgentActivitySnapshot;
    /** The last provider the user chose per kind; a tab switches to it when it is available. */
    preferredByKind: Record<string, string>;
    onManageLocal: () => void;
  },
): RuntimeProviderGroup[] {
  return PROVIDER_TABS.flatMap(({ kind, label, always }) => {
    const members = providers.filter((provider) => provider.kind === kind);
    if (members.length === 0 && !always) return [];
    const local = kind === "local";
    return [
      {
        id: kind,
        label,
        providers: members.map((provider) => {
          const status = activity.get(sessionKey(workspaceId, provider.id))?.status;
          return {
            id: provider.id,
            label: provider.label,
            available: provider.available,
            detail: provider.available ? null : provider.reason || null,
            activity: isBusy(status) ? status : null,
          };
        }),
        preferred: preferredByKind[kind] ?? null,
        emptyText: local ? "등록된 Local LLM이 없어요. 설정에서 추가하세요." : undefined,
        manage: local ? { label: "Local LLM 관리", onSelect: onManageLocal } : null,
      },
    ];
  });
}

/**
 * A provider confirmed gone: missing from a catalog that loaded in full. Not from one that failed to
 * load, nor while `providers.yaml` cannot be read (`error`): the list then holds only what could be
 * recovered (the Local LLMs managed in Settings), not that file's providers.
 */
export function isProviderGone(catalog: AgentProviderCatalog | undefined, providerId: string): boolean {
  return catalog !== undefined && !catalog.error && !catalog.providers.some((provider) => provider.id === providerId);
}

/**
 * The model picker's open state, lifted here because a provider switch shows another panel (each
 * (workspace, provider) has its own): the picker stays open in the panel `key`.
 */
interface PickerState {
  key: string;
  /**
   * What gets focus when it opens: the selected model (from the chip), or after a switch the control
   * the user switched with: the provider tab, or the provider row in the tab's list.
   */
  focus: RuntimePickerFocus;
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
  const titleRef = useRef<HTMLHeadingElement>(null);
  const [providerByWorkspace, setProviderByWorkspace] = usePersistentState("agent.provider", {}, parseStringRecord);
  // The last provider chosen per kind (e.g. which Local LLM), for every workspace.
  const [providerByKind, setProviderByKind] = usePersistentState("agent.providerByKind", {}, parseStringRecord);
  const [sessions, setSessions] = usePersistentState("agent.sessions", {}, parseStringRecord);

  // Every visited (workspace, provider) keeps its chat mounted, hidden while another is shown:
  // unmounting a chat cancels its run and drops its pending approval requests. First-visit order
  // (not recency), so a shown panel is never moved in the DOM.
  const [panels, setPanels] = useState<Panel[]>([]);

  const [creating, setCreating] = useState<{ project: Project; provider: AgentProvider } | null>(null);
  const workspaceId = activeWorkspace?.id;
  const catalog = providers.data;
  // The provider each workspace last showed (see keptProvider).
  const [shownProvider, setShownProvider] = useState<Record<string, string>>({});
  const remembered = workspaceId ? providerByWorkspace[workspaceId] : undefined;
  // A removed or unavailable provider can still have an approval or cancel endpoint in use.
  const requested = remembered ?? (workspaceId && shownProvider[workspaceId]);
  const requestedKey = workspaceId && requested ? sessionKey(workspaceId, requested) : null;
  const liveProvider =
    requestedKey && isBusy(activity.get(requestedKey)?.status)
      ? panels.find((panel) => panel.key === requestedKey)?.provider
      : null;
  const provider =
    catalog && workspaceId
      ? (liveProvider ??
        keptProvider(catalog, panels, workspaceId, remembered, shownProvider[workspaceId]) ??
        pickProvider(catalog.providers, remembered))
      : null;
  const activeKey = workspaceId && provider ? sessionKey(workspaceId, provider.id) : null;
  if (workspaceId && provider && shownProvider[workspaceId] !== provider.id) {
    setShownProvider({ ...shownProvider, [workspaceId]: provider.id });
  }

  // Belongs to one panel: showing any other panel (another workspace, a background run) closes it.
  const [picker, setPicker] = useState<PickerState | null>(null);
  if (picker && picker.key !== activeKey) setPicker(null);

  if (activeKey && activeWorkspace && provider && !panels.some((panel) => panel.key === activeKey)) {
    setPanels([...panels, { key: activeKey, projectId: activeWorkspace.project_id, workspace: activeWorkspace, provider }]);
  }

  const shownAt = useRef(new Map<string, number>());
  useEffect(() => {
    if (activeKey) shownAt.current.set(activeKey, performance.now());
  }, [activeKey]);

  // A panel goes only when its workspace is really gone (worktree removed, project unregistered)
  // or, once idle, its provider (e.g. a Local LLM deleted in Settings); never because a list
  // failed to load (or `providers.yaml` could not be read), or to make room while it is busy.
  useEffect(() => {
    const busy = (key: string) => isBusy(activity.get(key)?.status);
    const gone = (key: string, projectId: string, workspaceId: string, providerId: string) =>
      isWorkspaceGone(projects, workspaces, projectId, workspaceId) ||
      (isProviderGone(catalog, providerId) && !busy(key));
    for (const [key, item] of activity) {
      if (gone(key, item.projectId, item.workspaceId, item.providerId)) reportActivity(key, null);
    }
    setPanels((previous) =>
      prunePanels(previous, {
        activeKey,
        isGone: (panel) => gone(panel.key, panel.projectId, panel.workspace.id, panel.provider.id),
        isBusy: busy,
        lastShown: (key) => shownAt.current.get(key) ?? 0,
      }),
    );
  }, [activeKey, activity, projects, workspaces, catalog, reportActivity]);

  const sessionHandlers = useRef(new Map<string, (sessionId: string | null) => void>());
  const sessionHandler = (key: string) => {
    let handler = sessionHandlers.current.get(key);
    if (!handler) {
      handler = (sessionId) => {
        reportActivity(key, null);
        setSessions((previous) => {
          const next = { ...previous };
          if (sessionId) next[key] = sessionId;
          else delete next[key];
          return next;
        });
      };
      sessionHandlers.current.set(key, handler);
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
    (workspace: Workspace, chosen: AgentProvider) => {
      setPicker(null);
      dispatch({ type: "expandProject", projectId: workspace.project_id });
      dispatch({ type: "selectWorkspace", projectId: workspace.project_id, workspaceId: workspace.id });
      setProviderByWorkspace((previous) => ({ ...previous, [workspace.id]: chosen.id }));
      setProviderByKind((previous) => ({ ...previous, [chosen.kind]: chosen.id }));
    },
    [dispatch, setProviderByWorkspace, setProviderByKind],
  );

  // The provider is chosen in the model picker's tabs (the panel header has no control for it).
  // Switching shows that provider's own panel, whose picker opens with focus where the user chose
  // it: on the tab, or on the provider row when picked from the tab's list.
  const selectProvider = (workspace: Workspace, providerId: string, source: RuntimeProviderSource) => {
    const chosen = catalog?.providers.find((item) => item.id === providerId);
    if (!chosen?.available) return;
    setProviderByWorkspace((previous) => ({ ...previous, [workspace.id]: providerId }));
    setProviderByKind((previous) => ({ ...previous, [chosen.kind]: providerId }));
    setPicker({
      key: sessionKey(workspace.id, providerId),
      focus: source === "list" ? "provider-row" : "provider",
    });
  };
  const providerSwitch = (panel: Panel, workspace: Workspace): RuntimeProviderSwitch | undefined =>
    catalog
      ? {
          // A kept panel (see keptProvider) still lists its own provider, so the chip names it.
          groups: providerGroups(withProvider(catalog.providers, panel.provider), {
            workspaceId: workspace.id,
            activity,
            preferredByKind: providerByKind,
            onManageLocal: () => openSettings("providers"),
          }),
          selected: panel.provider.id,
          onSelect: (providerId, source) => selectProvider(workspace, providerId, source),
        }
      : undefined;
  const pickerOpenChange = (key: string) => (open: boolean) =>
    setPicker((previous) => (open ? { key, focus: "model" } : previous?.key === key ? null : previous));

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

  const tasks = [...activity].flatMap(([key, item]) => {
    // An idle panel may already have been evicted. Its saved session reopens on selection.
    const panel = panels.find((entry) => entry.key === key);
    const workspace = workspaces[item.projectId]?.data?.find((entry) => entry.id === item.workspaceId) ?? panel?.workspace;
    const listed = catalog?.providers.find((entry) => entry.id === item.providerId);
    const chosen = listed ?? panel?.provider;
    if (!workspace || !chosen) return [];
    const project = projects.data?.find((entry) => entry.id === item.projectId);
    const place = workspace.head && !workspace.branch
      ? `${basename(workspace.path)} · ${workspaceLabel(workspace)}`
      : workspaceLabel(workspace);
    return [{
      key,
      status: item.status,
      place: project ? `${project.name} · ${place}` : place,
      workspace,
      provider: chosen,
      unavailable: !listed?.available && !isBusy(item.status),
      current: key === activeKey,
    }];
  });
  const canCreate = activeProject?.is_git && activeProject.exists && catalog?.providers.some(
    (entry) => entry.id === provider?.id && entry.available,
  );

  return (
    <aside className="ss-agent" aria-label="에이전트" hidden={hidden}>
      <div className="ss-agent__bar">
        <Bot size={15} aria-hidden className="ss-agent__bar-icon" />
        <h2 ref={titleRef} className="ss-agent__title" tabIndex={-1}>에이전트</h2>
        <AgentTasks
          items={tasks}
          onShow={showPanel}
          onCreate={canCreate && provider ? () => setCreating({ project: activeProject, provider }) : undefined}
        />
      </div>
      {creating && (
        <CreateWorktreeDialog
          project={creating.project}
          onCreated={(workspace) => showPanel(workspace, creating.provider)}
          onClose={() => setCreating(null)}
        />
      )}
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
          const workspace = currentWorkspace(panel);
          return (
            <div key={panel.key} className="ss-agent__panel" hidden={!shown}>
              <AgentChat
                workspace={workspace}
                provider={currentProvider(panel)}
                active={shown}
                sessionId={sessions[panel.key]}
                onSessionChange={sessionHandler(panel.key)}
                onActivity={(status) => reportActivity(panel.key, {
                  status,
                  projectId: panel.projectId,
                  workspaceId: workspace.id,
                  providerId: panel.provider.id,
                })}
                activeTerminal={shown ? activeTerminal : null}
                planHost={planHost}
                agentTitleRef={titleRef}
                providerSwitch={providerSwitch(panel, workspace)}
                pickerOpen={shown && picker?.key === panel.key}
                pickerFocus={picker?.focus}
                onPickerOpenChange={pickerOpenChange(panel.key)}
              />
            </div>
          );
        })}
      </div>
    </aside>
  );
}

/** `providers` with `provider` first when it is missing (as a kept panel last saw it). */
function withProvider(providers: AgentProvider[], provider: AgentProvider): AgentProvider[] {
  return providers.some((item) => item.id === provider.id) ? providers : [provider, ...providers];
}

const TASK_STATES = {
  running: { label: "실행 중", Icon: Bot },
  awaiting_user: { label: "응답 대기", Icon: ShieldQuestion },
  completed: { label: "완료", Icon: CircleCheck },
  failed: { label: "실패", Icon: CircleX },
  cancelled: { label: "취소", Icon: Ban },
};

interface TaskItem {
  key: string;
  status: AgentActivity;
  place: string;
  workspace: Workspace;
  provider: AgentProvider;
  current: boolean;
  unavailable: boolean;
}

function AgentTasks({ items, onShow, onCreate }: {
  items: TaskItem[];
  onShow: (workspace: Workspace, provider: AgentProvider) => void;
  onCreate?: () => void;
}) {
  if (!items.length && !onCreate) return null;
  const waiting = items.filter((item) => item.status === "awaiting_user").length;
  const running = items.filter((item) => item.status === "running").length;
  const badge = waiting ? `응답 대기 ${waiting}` : running ? `실행 중 ${running}` : null;
  const summary = [
    `에이전트 작업 ${items.length}개`,
    running && `실행 중 ${running}개`,
    waiting && `응답 대기 ${waiting}개`,
  ].filter(Boolean).join(" · ");
  return (
    <MenuButton
      label={summary}
      className={`ss-agent__background${waiting > 0 ? " ss-agent__background--approval" : ""}`}
      align="end"
      sections={[
        {
          id: "tasks",
          label: "에이전트 작업",
          items: items.map(({ key, status, place, workspace, provider, current, unavailable }) => {
            const { label, Icon } = TASK_STATES[status];
            return {
              id: key,
              label: <span title={workspace.path}>{place}</span>,
              description: `${provider.label} · ${label}${unavailable ? " · Provider 사용 불가" : ""}`,
              icon: <Icon className="ss-agent-task-icon" data-status={status} size={15} aria-hidden />,
              meta: current ? "현재" : undefined,
              disabled: unavailable,
              onSelect: () => onShow(workspace, provider),
            };
          }),
        },
        {
          id: "start",
          items: onCreate ? [{
            id: "new-worktree",
            label: "새 Worktree에서 작업…",
            icon: <GitBranchPlus size={15} aria-hidden />,
            onSelect: onCreate,
          }] : [],
        },
      ]}
    >
      {badge ? <span className="ss-agent__background-dot" aria-hidden /> : <ListChecks size={14} aria-hidden />}
      <span aria-hidden>{badge ?? (items.length ? `작업 ${items.length}` : "작업")}</span>
      <ChevronDown size={12} aria-hidden />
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
