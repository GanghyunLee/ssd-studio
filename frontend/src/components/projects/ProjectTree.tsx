import {
  ChevronRight,
  CircleExclamationPoint,
  Ellipsis,
  Folder,
  FolderGit2,
  FolderPlus,
  GitBranch,
  GitBranchPlus,
  Lock,
  Pencil,
  Trash,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { errorMessage, type Project, type Terminal, type Workspace } from "../../api";
import { TASK_STATES, useBusyAgentTasks, type BusyAgentTask } from "../../state/agentActivity";
import { useProjects, type WorkspaceList } from "../../state/projects";
import { useSelection } from "../../state/selection";
import { useTerminals } from "../../state/terminals";
import { ProviderIcon } from "../agent/ProviderIcon";
import { Button } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { EmptyState, InlineError } from "../ui/Feedback";
import { MenuButton } from "../ui/Menu";
import { LoadingBlock, Spinner } from "../ui/Spinner";
import { useNotify } from "../ui/Toasts";
import { usePathMenuSections } from "../usePathMenuSections";
import { workspaceLabel } from "./workspaceLabel";
import { CreateWorktreeDialog, RemoveWorktreeDialog } from "./WorktreeDialogs";

type DialogState =
  | { type: "worktree"; project: Project }
  | { type: "removeWorktree"; project: Project; workspace: Workspace }
  | { type: "unregister"; project: Project }
  | null;

interface TerminalActivity {
  count: number;
  agent: boolean;
}

function activityByWorkspace(terminals: Terminal[]): Map<string, TerminalActivity> {
  const result = new Map<string, TerminalActivity>();
  for (const terminal of terminals) {
    if (!terminal.workspace_id || terminal.status !== "running") continue;
    const entry = result.get(terminal.workspace_id) ?? { count: 0, agent: false };
    entry.count += 1;
    entry.agent ||= terminal.controller === "agent";
    result.set(terminal.workspace_id, entry);
  }
  return result;
}

export interface ProjectTreeProps {
  onAddProject: () => void;
  /** A newly registered project whose main workspace should be selected once listed. */
  pendingProjectId: string | null;
  onPendingHandled: () => void;
}

function groupBy<T>(items: T[], key: (item: T) => string) {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const id = key(item);
    const group = groups.get(id);
    if (group) group.push(item);
    else groups.set(id, [item]);
  }
  return groups;
}

export function ProjectTree({ onAddProject, pendingProjectId, onPendingHandled }: ProjectTreeProps) {
  const { projects, workspaces } = useProjects();
  const { state, dispatch } = useSelection();
  const { terminals } = useTerminals();
  const agents = useBusyAgentTasks();
  const byProject = useMemo(() => groupBy(agents, (task) => task.projectId), [agents]);
  const names = useMemo(() => groupBy(projects.data ?? [], (project) => project.name), [projects.data]);
  const [dialog, setDialog] = useState<DialogState>(null);
  const activity = useMemo(() => activityByWorkspace(terminals), [terminals]);

  // Select the main workspace of a just-registered project as soon as its list arrives.
  const pendingList = pendingProjectId ? workspaces[pendingProjectId] : undefined;
  useEffect(() => {
    if (!pendingProjectId || !pendingList || pendingList.status === "loading") return;
    const main = pendingList.data?.find((workspace) => workspace.is_main) ?? pendingList.data?.[0];
    if (main) dispatch({ type: "selectWorkspace", projectId: pendingProjectId, workspaceId: main.id });
    dispatch({ type: "expandProject", projectId: pendingProjectId });
    onPendingHandled();
  }, [pendingProjectId, pendingList, dispatch, onPendingHandled]);

  if (projects.status === "loading") return <LoadingBlock>프로젝트를 불러오는 중…</LoadingBlock>;
  const failure = projects.status === "error" || projects.error != null ? (
    <InlineError title="프로젝트 목록을 불러오지 못했습니다" error={projects.error} onRetry={projects.reload} />
  ) : null;
  const list = projects.data ?? [];
  if (list.length === 0) {
    return failure ?? (
      <EmptyState
        compact
        icon={<FolderPlus size={18} aria-hidden />}
        title="등록된 프로젝트 없음"
      >
        <Button size="sm" variant="primary" onClick={onAddProject}>
          프로젝트 추가
        </Button>
      </EmptyState>
    );
  }

  return (
    <>
      {failure}
      <ul className="ss-tree" aria-label="프로젝트와 Workspace">
        {list.map((project) => (
          <ProjectNode
            key={project.id}
            project={project}
            workspaces={workspaces[project.id]}
            expanded={!state.collapsedProjects.includes(project.id)}
            activeWorkspaceId={state.projectId === project.id ? state.workspaceId : null}
            activity={activity}
            agents={byProject.get(project.id) ?? []}
            sharedName={(names.get(project.name)?.length ?? 0) > 1}
            onDialog={setDialog}
          />
        ))}
      </ul>
      {dialog?.type === "worktree" && (
        <CreateWorktreeDialog
          project={dialog.project}
          onCreated={(workspace) =>
            dispatch({ type: "selectWorkspace", projectId: workspace.project_id, workspaceId: workspace.id })
          }
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.type === "removeWorktree" && (
        <RemoveWorktreeDialog project={dialog.project} workspace={dialog.workspace} onClose={() => setDialog(null)} />
      )}
      {dialog?.type === "unregister" && (
        <UnregisterDialog project={dialog.project} onClose={() => setDialog(null)} />
      )}
    </>
  );
}

function UnregisterDialog({ project, onClose }: { project: Project; onClose: () => void }) {
  const { deleteProject } = useProjects();
  const { dispatch } = useSelection();
  return (
    <ConfirmDialog
      title="프로젝트 등록 해제"
      tone="danger"
      confirmLabel="등록 해제"
      message={
        <>
          <p>
            등록 해제 대상 · <strong>{project.name}</strong>
          </p>
          <p>
            <strong>디스크의 파일과 Git Worktree는 삭제되지 않습니다.</strong>
          </p>
          <p className="ss-path-line" title={project.path}>
            {project.path}
          </p>
        </>
      }
      onConfirm={async () => {
        await deleteProject(project.id);
        dispatch({ type: "forgetProject", projectId: project.id });
      }}
      onClose={onClose}
    />
  );
}

interface ProjectNodeProps {
  project: Project;
  workspaces: WorkspaceList | undefined;
  expanded: boolean;
  activeWorkspaceId: string | null;
  activity: Map<string, TerminalActivity>;
  agents: BusyAgentTask[];
  sharedName: boolean;
  onDialog: (dialog: DialogState) => void;
}

function ProjectNode({ project, workspaces, expanded, activeWorkspaceId, activity, agents, sharedName, onDialog }: ProjectNodeProps) {
  const { dispatch } = useSelection();
  const { reloadWorkspaces } = useProjects();
  const [renaming, setRenaming] = useState(false);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  useEffect(() => {
    if (!renaming && returnFocus.current) {
      returnFocus.current = false;
      toggleRef.current?.focus();
    }
  }, [renaming]);
  const rowRef = useRef<HTMLDivElement>(null);
  const getPathSections = usePathMenuSections({ projectId: project.id, root: project.path, available: project.exists });
  const groupId = `ss-project-${project.id}`;
  const ProjectIcon = project.is_git ? FolderGit2 : Folder;
  const list = workspaces?.data ?? [];
  const markers = useMemo(() => {
    const projectLabel = sharedName ? `${project.name} (${project.path})` : project.name;
    return agentMarkers(projectLabel, agents, list);
  }, [project, sharedName, agents, list]);
  const byWorkspace = useMemo(() => groupBy(markers, (marker) => marker.workspaceId), [markers]);

  return (
    <li className="ss-tree__project" data-missing={!project.exists || undefined}>
      <div ref={rowRef} className="ss-tree__row ss-tree__row--project">
        {renaming ? (
          <RenameInput project={project} onDone={(refocus) => {
            returnFocus.current = refocus;
            setRenaming(false);
          }} />
        ) : (
          <button
            type="button"
            className="ss-tree__toggle"
            ref={toggleRef}
            onKeyDown={(event) => {
              if (event.ctrlKey || event.altKey || event.metaKey || event.shiftKey ||
                  event.nativeEvent.isComposing || event.keyCode === 229) return;
              if (event.key === "F2") {
                event.preventDefault();
                setRenaming(true);
              } else if (event.key === (expanded ? "ArrowLeft" : "ArrowRight")) {
                event.preventDefault();
                dispatch({ type: "toggleProject", projectId: project.id });
              }
            }}
            aria-expanded={expanded}
            aria-controls={groupId}
            onClick={() => dispatch({ type: "toggleProject", projectId: project.id })}
            title={project.path}
          >
            <ChevronRight size={14} aria-hidden className="ss-tree__chevron" />
            <ProjectIcon size={15} aria-hidden className="ss-tree__icon" />
            <span className="ss-tree__name" title={project.name}>{project.name}</span>{" "}
            {!project.exists && (
              <span className="ss-tree__flag ss-tree__flag--danger" title={`경로를 찾을 수 없습니다: ${project.path}`}>
                <CircleExclamationPoint size={12} aria-hidden />
                경로 없음
              </span>
            )}
            {project.exists && !project.is_git && (
              <span className="ss-tree__flag" title="Git 저장소가 아닙니다. 루트 폴더 하나만 Workspace로 사용합니다.">
                Git 아님
              </span>
            )}
          </button>
        )}
        {!renaming && !expanded && <AgentMarkers markers={markers} />}
        {!renaming && (
          <div className="ss-tree__actions">
            {project.is_git && project.exists && (
              <button
                type="button"
                className="ss-tree__action"
                aria-label={`${project.name}에 새 Worktree`}
                title="새 Worktree"
                onClick={() => onDialog({ type: "worktree", project })}
              >
                <GitBranchPlus size={14} aria-hidden />
              </button>
            )}
            <MenuButton
              label={`${project.name} 작업`}
              className="ss-tree__action"
              align="end"
              contextTrigger={rowRef}
              getSections={() => [
                {
                  id: "project",
                  items: [
                    ...(project.is_git && project.exists
                      ? [
                          {
                            id: "worktree",
                            label: "새 Worktree…",
                            icon: <GitBranchPlus size={14} aria-hidden />,
                            onSelect: () => onDialog({ type: "worktree", project }),
                          },
                        ]
                      : []),
                    {
                      id: "rename",
                      label: "이름 변경",
                      meta: <kbd className="ss-kbd">F2</kbd>,
                      icon: <Pencil size={14} aria-hidden />,
                      onSelect: () => setRenaming(true),
                    },
                  ],
                },
                ...getPathSections(),
                {
                  id: "danger",
                  items: [
                    {
                      id: "unregister",
                      label: "등록 해제…",
                      description: "파일은 삭제되지 않습니다",
                      icon: <Trash size={14} aria-hidden />,
                      tone: "danger",
                      onSelect: () => onDialog({ type: "unregister", project }),
                    },
                  ],
                },
              ]}
            >
              <Ellipsis size={14} aria-hidden />
            </MenuButton>
          </div>
        )}
      </div>
      {expanded && (
        <ul id={groupId} className="ss-tree__workspaces" aria-label={`${project.name}의 Workspace`}>
          {workspaces?.status === "loading" && !workspaces.data && (
            <li className="ss-tree__status">
              <Spinner size={11} /> Workspace 확인 중…
            </li>
          )}
          {workspaces?.status === "error" && (
            <li className="ss-tree__status ss-tree__status--error">
              <details>
                <summary>{project.exists ? "Workspace를 불러오지 못했습니다" : "폴더가 없어 Workspace를 확인할 수 없습니다"}</summary>
                <span>{errorMessage(workspaces.error)}</span>
              </details>
              <button type="button" className="ss-link-button" onClick={() => reloadWorkspaces(project.id)}>
                다시 시도
              </button>
            </li>
          )}
          {list.map((workspace) => (
            <WorkspaceRow
              key={workspace.id}
              project={project}
              workspace={workspace}
              active={workspace.id === activeWorkspaceId}
              activity={activity.get(workspace.id)}
              markers={byWorkspace.get(workspace.id)}
              onDialog={onDialog}
            />
          ))}
        </ul>
      )}
    </li>
  );
}

interface WorkspaceRowProps {
  project: Project;
  workspace: Workspace;
  active: boolean;
  activity: TerminalActivity | undefined;
  markers?: AgentMarker[];
  onDialog: (dialog: DialogState) => void;
}

interface AgentMarker {
  key: string;
  workspaceId: string;
  kind: string;
  status: BusyAgentTask["status"];
  label: string;
  open: () => void;
}

function agentMarkers(project: string, agents: BusyAgentTask[], workspaces: Workspace[]): AgentMarker[] {
  if (!agents.length) return [];
  const places = new Map(workspaces.map((item) => [item.id, item]));
  const branches = groupBy(workspaces, workspaceLabel);
  const duplicateKey = (task: BusyAgentTask) =>
    JSON.stringify([task.dev, task.workspaceId, task.provider.label, task.title]);
  const groups = groupBy(agents, duplicateKey);
  const seen = new Map<string, number>();
  return agents.map((task) => {
    const { key, dev, workspaceId, provider, title, status, open } = task;
    const workspace = places.get(workspaceId);
    const place = workspace ? workspaceLabel(workspace) : workspaceId;
    const shared = (branches.get(place)?.length ?? 0) > 1;
    const id = duplicateKey(task);
    const number = (seen.get(id) ?? 0) + 1;
    seen.set(id, number);
    const label = [
      dev ? "Dev Studio" : "SSD Studio", project,
      workspace && (shared || (!workspace.branch && workspace.head)) ? `${place} (${workspace.path})` : place,
      provider.kind === "local" ? `Local LLM (${provider.label})` : provider.label,
      (groups.get(id)?.length ?? 0) > 1 ? `${title} (대화 ${number})` : title,
      TASK_STATES[status],
    ].join(" · ");
    return { key, workspaceId, kind: provider.kind, status, label, open };
  });
}

function AgentMarkers({ markers }: { markers?: AgentMarker[] }) {
  if (!markers?.length) return null;
  return (
    <div className="ss-tree__agents">
      {markers.map(({ key, kind, status, label, open }) => (
        <button key={key} type="button" className="ss-tree__agent" data-status={status}
          title={label} aria-label={`대화 열기 · ${label}`} onClick={open}>
          <ProviderIcon kind={kind} size={15} />
        </button>
      ))}
    </div>
  );
}

function WorkspaceRow({ project, workspace, active, activity, markers, onDialog }: WorkspaceRowProps) {
  const { dispatch } = useSelection();
  const rowRef = useRef<HTMLLIElement>(null);
  const getPathSections = usePathMenuSections({
    projectId: project.id, workspaceId: workspace.id, root: workspace.path,
    available: project.exists && !workspace.prunable,
  });
  const label = workspaceLabel(workspace);
  const removable = workspace.kind === "worktree" && !workspace.is_main;
  const Icon = project.is_git ? GitBranch : Folder;

  return (
    <li ref={rowRef} className="ss-tree__row ss-tree__row--workspace" data-active={active || undefined}>
      <button
        type="button"
        className="ss-tree__select"
        aria-current={active ? "true" : undefined}
        onClick={() => dispatch({ type: "selectWorkspace", projectId: project.id, workspaceId: workspace.id })}
        title={workspace.path}
      >
        <Icon size={13} aria-hidden className="ss-tree__icon" />
        <span className="ss-tree__name" title={label}>{label}</span>{" "}
        {workspace.kind === "worktree" && <span className="ss-tree__tag">worktree</span>}{" "}
        {workspace.locked && (
          <span className="ss-tree__flag" title="잠긴 Worktree입니다 (git worktree lock)">
            <Lock size={11} aria-hidden />
            <span className="ss-visually-hidden">잠김</span>
          </span>
        )}
        {workspace.prunable && (
          <span className="ss-tree__flag ss-tree__flag--warning" title="Worktree 폴더가 없습니다. git worktree prune으로 정리할 수 있습니다.">
            정리 필요
          </span>
        )}
        {activity && (
          <span
            className="ss-tree__terminals"
            data-agent={activity.agent || undefined}
            title={`실행 중인 터미널 ${activity.count}개${activity.agent ? " · 에이전트 실행 중" : ""}`}
          >
            {activity.count}
          </span>
        )}
      </button>
      <AgentMarkers markers={markers} />
      <div className="ss-tree__actions">
        <MenuButton
          label={`${label} 작업`}
          className="ss-tree__action"
          align="end"
          contextTrigger={rowRef}
          getSections={() => [
            ...getPathSections(),
            {
              id: "danger",
              items: removable
                ? [
                    {
                      id: "remove",
                      label: "Worktree 제거…",
                      icon: <Trash size={14} aria-hidden />,
                      tone: "danger",
                      onSelect: () => onDialog({ type: "removeWorktree", project, workspace }),
                    },
                  ]
                : [],
            },
          ]}
        >
          <Ellipsis size={14} aria-hidden />
        </MenuButton>
      </div>
    </li>
  );
}

function RenameInput({ project, onDone }: { project: Project; onDone: (refocus: boolean) => void }) {
  const { renameProject } = useProjects();
  const notify = useNotify();
  const [value, setValue] = useState(project.name);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const finished = useRef(false);

  useEffect(() => {
    inputRef.current?.focus();
    inputRef.current?.select();
  }, []);

  async function commit(fromKeyboard = false) {
    if (finished.current) return;
    const name = value.trim();
    if (!name || name === project.name) {
      finished.current = true;
      onDone(fromKeyboard);
      return;
    }
    finished.current = true;
    setBusy(true);
    try {
      await renameProject(project.id, name);
      onDone(fromKeyboard && document.activeElement === inputRef.current);
    } catch (error) {
      finished.current = false;
      notify.error("이름을 바꾸지 못했습니다", error);
      setBusy(false);
      inputRef.current?.focus();
    }
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (busy || event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter") {
      event.preventDefault();
      void commit(true);
    } else if (event.key === "Escape") {
      event.preventDefault();
      finished.current = true;
      onDone(true);
    }
  }

  return (
    <input
      ref={inputRef}
      className="ss-input ss-tree__rename"
      value={value}
      aria-label="프로젝트 이름"
      readOnly={busy}
      aria-busy={busy || undefined}
      onChange={(event) => setValue(event.target.value)}
      onKeyDown={handleKeyDown}
      onBlur={() => void commit()}
    />
  );
}
