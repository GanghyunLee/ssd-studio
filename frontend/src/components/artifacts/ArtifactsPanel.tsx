import { ChevronDown, ChevronUp, Package, Plus } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import type { Artifact } from "../../api";
import { useEnvironments } from "../../state/catalog";
import { useStudioEvents } from "../../state/events";
import { useSelection } from "../../state/selection";
import { useApi } from "../../state/StudioContext";
import { useTerminals } from "../../state/terminals";
import { useResource } from "../../state/useResource";
import { Button, IconButton } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { Badge, EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { useNotify } from "../ui/Toasts";
import { EnvironmentBadge } from "../terminal/environment";
import { splitArgs } from "./args";
import { ArtifactEditor } from "./ArtifactEditor";
import { ArtifactRunner, terminalTarget, type CaptureState } from "./ArtifactRunner";

function without<T>(record: Record<string, T>, key: string): Record<string, T> {
  if (!(key in record)) return record;
  const next = { ...record };
  delete next[key];
  return next;
}

export interface ArtifactsPanelProps {
  /** Only the header bar is visible. */
  collapsed: boolean;
  onToggleCollapsed: () => void;
}

/**
 * "실행 파일" panel of the active project: registered CLI artifacts, run in a terminal or with
 * captured output (architecture.md §4.2 `/projects/{id}/artifacts`).
 */
export function ArtifactsPanel({ collapsed, onToggleCollapsed }: ArtifactsPanelProps) {
  const api = useApi();
  const notify = useNotify();
  const { activeProject, activeWorkspace, activeTerminal, selectTerminal } = useSelection();
  const terminals = useTerminals();
  const environments = useEnvironments();
  const bodyId = useId();

  const projectId = activeProject?.id ?? null;
  const artifacts = useResource(projectId, (signal) =>
    projectId ? api.listArtifacts(projectId, signal) : Promise.resolve([]),
  );
  useStudioEvents(["artifacts_changed"], artifacts.reload);

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [editing, setEditing] = useState<{ artifact: Artifact | null } | null>(null);
  const [deleting, setDeleting] = useState<Artifact | null>(null);
  const [extraArgs, setExtraArgs] = useState<Record<string, string>>({});
  const [captures, setCaptures] = useState<Record<string, CaptureState>>({});
  const [terminalBusy, setTerminalBusy] = useState<string | null>(null);
  const controllers = useRef(new Map<string, AbortController>());

  // Unmounting abandons pending captures.
  useEffect(() => {
    const pending = controllers.current;
    return () => {
      for (const controller of pending.values()) controller.abort();
    };
  }, []);

  const isRemote = (artifact: Artifact) =>
    environments.data?.find((environment) => environment.id === artifact.environment_id)?.location === "remote";

  /**
   * Runs happen "in" the active workspace (e.g. a worktree): the server resolves relative artifact
   * paths and the default cwd against its folder and files a new terminal under it.
   */
  const workspaceFor = (artifact: Artifact) =>
    activeWorkspace?.project_id === artifact.project_id ? activeWorkspace.id : undefined;

  const list = artifacts.data ?? [];
  const selected = list.find((artifact) => artifact.id === selectedId) ?? list[0] ?? null;
  const count = activeProject && artifacts.data ? artifacts.data.length : undefined;

  function forget(artifactId: string) {
    controllers.current.get(artifactId)?.abort();
    controllers.current.delete(artifactId);
    setCaptures((previous) => without(previous, artifactId));
    setExtraArgs((previous) => without(previous, artifactId));
  }

  async function capture(artifact: Artifact) {
    const args = splitArgs(extraArgs[artifact.id] ?? "");
    controllers.current.get(artifact.id)?.abort();
    const controller = new AbortController();
    controllers.current.set(artifact.id, controller);
    setCaptures((previous) => ({ ...previous, [artifact.id]: { status: "running", args } }));
    try {
      const result = await api.captureArtifact(
        artifact.project_id,
        artifact.id,
        { ...(args.length > 0 ? { args } : {}), workspaceId: workspaceFor(artifact) },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setCaptures((previous) => ({ ...previous, [artifact.id]: { status: "done", args, result } }));
    } catch (error) {
      if (controller.signal.aborted) return;
      setCaptures((previous) => ({ ...previous, [artifact.id]: { status: "error", args, error } }));
    } finally {
      if (controllers.current.get(artifact.id) === controller) controllers.current.delete(artifact.id);
    }
  }

  function cancelCapture(artifactId: string) {
    controllers.current.get(artifactId)?.abort();
    controllers.current.delete(artifactId);
    setCaptures((previous) => without(previous, artifactId));
  }

  async function runInTerminal(artifact: Artifact) {
    const args = splitArgs(extraArgs[artifact.id] ?? "");
    const target = terminalTarget(artifact, activeTerminal, isRemote(artifact));
    if (target.kind === "none") return;
    setTerminalBusy(artifact.id);
    try {
      const terminalId = target.kind === "current" ? target.terminal.id : undefined;
      const { terminal_id } = await api.runArtifactInTerminal(artifact.project_id, artifact.id, {
        args: args.length > 0 ? args : undefined,
        terminalId,
        workspaceId: workspaceFor(artifact),
      });
      // A new terminal: list it now rather than after the terminals_changed round trip.
      if (!terminalId) terminals.reload();
      selectTerminal(terminal_id);
    } catch (error) {
      notify.error("터미널에서 실행하지 못했습니다", error);
    } finally {
      setTerminalBusy(null);
    }
  }

  function handleListKeyDown(event: KeyboardEvent<HTMLUListElement>) {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    if (!selected) return;
    event.preventDefault();
    const index = list.findIndex((artifact) => artifact.id === selected.id);
    const next = list[index + (event.key === "ArrowDown" ? 1 : -1)];
    if (!next) return;
    setSelectedId(next.id);
    event.currentTarget
      .querySelector<HTMLButtonElement>(`[data-artifact-id="${CSS.escape(next.id)}"]`)
      ?.focus();
  }

  function renderBody() {
    if (!activeProject) {
      return (
        <EmptyState
          compact
          icon={<Package size={18} aria-hidden />}
          title="선택된 프로젝트가 없습니다"
          description="프로젝트를 선택하면 실행 파일을 등록하고 실행할 수 있습니다."
        />
      );
    }
    if (artifacts.status === "loading") return <LoadingBlock>실행 파일 목록을 불러오는 중…</LoadingBlock>;
    if (artifacts.status === "error") {
      return (
        <InlineError
          title="실행 파일 목록을 불러오지 못했습니다"
          error={artifacts.error}
          onRetry={artifacts.reload}
        />
      );
    }
    if (list.length === 0) {
      return (
        <EmptyState
          compact
          icon={<Package size={18} aria-hidden />}
          title="등록된 실행 파일이 없습니다"
          description="빌드 결과물 같은 CLI 실행 파일을 등록하면 터미널에서 실행하거나 출력을 캡처할 수 있습니다."
        >
          <Button
            variant="primary"
            size="sm"
            icon={<Plus size={13} aria-hidden />}
            onClick={() => setEditing({ artifact: null })}
          >
            실행 파일 등록
          </Button>
        </EmptyState>
      );
    }

    const environment = selected
      ? environments.data?.find((item) => item.id === selected.environment_id)
      : undefined;

    return (
      <div className="ss-artifacts__split">
        <div className="ss-artifacts__list-column">
          {artifacts.error !== null && (
            <InlineError title="목록을 새로 고치지 못했습니다" error={artifacts.error} onRetry={artifacts.reload} />
          )}
          <ul className="ss-artifacts__list" aria-label="등록된 실행 파일" onKeyDown={handleListKeyDown}>
            {list.map((artifact) => {
              const itemEnvironment = environments.data?.find((item) => item.id === artifact.environment_id);
              const isSelected = artifact.id === selected?.id;
              return (
                <li key={artifact.id}>
                  <button
                    type="button"
                    className="ss-artifact-item"
                    data-artifact-id={artifact.id}
                    aria-current={isSelected ? "true" : undefined}
                    tabIndex={isSelected ? 0 : -1}
                    onClick={() => setSelectedId(artifact.id)}
                  >
                    <span className="ss-artifact-item__top">
                      <span className="ss-artifact-item__name ss-truncate">{artifact.name}</span>
                      {itemEnvironment ? (
                        <EnvironmentBadge environment={itemEnvironment} variant="compact" />
                      ) : (
                        <Badge tone="subtle">{artifact.environment_id}</Badge>
                      )}
                    </span>
                    <span className="ss-artifact-item__path ss-mono ss-truncate" title={artifact.path}>
                      {artifact.path}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
        {selected && (
          <div className="ss-artifacts__runner-column">
            <ArtifactRunner
              key={selected.id}
              artifact={selected}
              environment={environment}
              environmentsReady={environments.status === "ready"}
              extraArgs={extraArgs[selected.id] ?? ""}
              onExtraArgsChange={(text) => setExtraArgs((previous) => ({ ...previous, [selected.id]: text }))}
              target={terminalTarget(selected, activeTerminal, isRemote(selected))}
              terminalBusy={terminalBusy === selected.id}
              onRunInTerminal={() => void runInTerminal(selected)}
              capture={captures[selected.id]}
              onCapture={() => void capture(selected)}
              onCancelCapture={() => cancelCapture(selected.id)}
              onEdit={() => setEditing({ artifact: selected })}
              onDelete={() => setDeleting(selected)}
            />
          </div>
        )}
      </div>
    );
  }

  const defaultEnvironmentId =
    activeTerminal?.environment.available ? activeTerminal.environment.id : undefined;

  return (
    <section className="ss-artifacts" aria-label="실행 파일" data-collapsed={collapsed || undefined}>
      <header
        className="ss-artifacts__header"
        onDoubleClick={(event) => {
          if (!(event.target as HTMLElement).closest("button")) onToggleCollapsed();
        }}
      >
        <Package size={14} aria-hidden className="ss-artifacts__header-icon" />
        <h2 className="ss-artifacts__title">실행 파일</h2>
        {activeProject && (
          <span className="ss-artifacts__project ss-truncate" title={activeProject.path}>
            {activeProject.name}
          </span>
        )}
        {count !== undefined && <Badge tone="neutral">{count}</Badge>}
        <span className="ss-artifacts__spacer" />
        {!collapsed && activeProject && (
          <Button
            size="sm"
            variant="ghost"
            icon={<Plus size={13} aria-hidden />}
            onClick={() => setEditing({ artifact: null })}
          >
            등록
          </Button>
        )}
        <IconButton
          size="sm"
          label={collapsed ? "실행 파일 패널 펼치기" : "실행 파일 패널 접기"}
          aria-expanded={!collapsed}
          aria-controls={collapsed ? undefined : bodyId}
          icon={collapsed ? <ChevronUp size={14} aria-hidden /> : <ChevronDown size={14} aria-hidden />}
          onClick={onToggleCollapsed}
        />
      </header>

      {!collapsed && (
        <div id={bodyId} className="ss-artifacts__body">
          {renderBody()}
        </div>
      )}

      {editing && activeProject && (
        <ArtifactEditor
          projectId={activeProject.id}
          artifact={editing.artifact}
          defaultEnvironmentId={defaultEnvironmentId}
          onSaved={(saved) => {
            artifacts.reload();
            setSelectedId(saved.id);
          }}
          onClose={() => setEditing(null)}
        />
      )}

      {deleting && activeProject && (
        <ConfirmDialog
          title="실행 파일 삭제"
          tone="danger"
          confirmLabel="삭제"
          message={
            <>
              <strong>{deleting.name}</strong> 등록을 삭제합니다. 디스크의 실행 파일은 삭제되지 않습니다.
            </>
          }
          onConfirm={async () => {
            await api.deleteArtifact(activeProject.id, deleting.id);
            forget(deleting.id);
            artifacts.reload();
          }}
          onClose={() => setDeleting(null)}
        />
      )}
    </section>
  );
}
