import { FolderOpen, Package, Pencil, Plus, Trash } from "lucide-react";
import { useState } from "react";
import type { Artifact } from "../../api";
import { useArtifacts } from "../../state/artifacts";
import { useEnvironments } from "../../state/catalog";
import { useSelection } from "../../state/selection";
import { useApi } from "../../state/StudioContext";
import { ArtifactEditor } from "../artifacts/ArtifactEditor";
import { artifactCommandSummary, artifactCommandText } from "../artifacts/artifactText";
import { useShell } from "../layout/shellContext";
import { EnvironmentBadge } from "../terminal/environment";
import { Button, IconButton } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { Badge, EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { useNotify } from "../ui/Toasts";
import { SettingsHeader } from "./settingsCommon";

type Editing = { artifact: Artifact | null } | null;

/**
 * Settings › 실행 파일: the active project's artifacts, added, edited and deleted here. They run
 * from the "+" menu of the tab strip, not from here (architecture.md §9.2).
 */
export function ArtifactsSettings() {
  const api = useApi();
  const notify = useNotify();
  const { dev } = useShell();
  const { activeProject, activeTerminal } = useSelection(dev);
  const environments = useEnvironments();
  const projectId = activeProject?.id ?? null;
  const artifacts = useArtifacts(projectId);
  const [editing, setEditing] = useState<Editing>(null);
  const [deleting, setDeleting] = useState<Artifact | null>(null);

  if (!activeProject) {
    return (
      <>
        <SettingsHeader title="실행 파일" />
        <EmptyState
          compact
          icon={<FolderOpen size={18} aria-hidden />}
          title="선택된 프로젝트가 없습니다"
          description="실행 파일은 프로젝트마다 등록합니다. 왼쪽에서 프로젝트를 선택하세요."
        />
      </>
    );
  }

  const list = artifacts.data ?? [];

  return (
    <>
      <SettingsHeader
        title="실행 파일"
        description={
          <>
            <strong>{activeProject.name}</strong> 프로젝트의 실행 파일입니다. 터미널 탭 바의 + 메뉴에서 새 터미널로
            실행합니다.
          </>
        }
        actions={
          <Button
            size="sm"
            variant="primary"
            icon={<Plus size={13} aria-hidden />}
            onClick={() => setEditing({ artifact: null })}
          >
            실행 파일 추가
          </Button>
        }
      />

      {artifacts.status === "loading" && <LoadingBlock>실행 파일 목록을 불러오는 중…</LoadingBlock>}
      {artifacts.status === "error" && (
        <InlineError title="실행 파일 목록을 불러오지 못했습니다" error={artifacts.error} onRetry={artifacts.reload} />
      )}
      {artifacts.status === "ready" && artifacts.error !== null && (
        <InlineError title="목록을 새로 고치지 못했습니다" error={artifacts.error} onRetry={artifacts.reload} />
      )}
      {artifacts.status === "ready" && list.length === 0 && (
        <EmptyState
          compact
          icon={<Package size={18} aria-hidden />}
          title="등록된 실행 파일이 없습니다"
          description="빌드 결과물 같은 CLI 실행 파일이나 자주 쓰는 명령을 등록해 두면 + 메뉴에서 새 터미널로 실행할 수 있습니다."
        />
      )}
      {list.length > 0 && (
        <ul className="ss-settings-card ss-settings-list" aria-label="실행 파일 목록">
          {list.map((artifact) => {
            const environment = environments.data?.find((item) => item.id === artifact.environment_id);
            return (
              <li key={artifact.id} className="ss-settings-row">
                <div className="ss-settings-row__main">
                  <div className="ss-settings-row__title">
                    <span className="ss-truncate">{artifact.name}</span>
                    {environment ? (
                      <EnvironmentBadge environment={environment} />
                    ) : (
                      <Badge tone="subtle" title="실행 환경 목록에 없습니다">
                        {artifact.environment_id}
                      </Badge>
                    )}
                  </div>
                  <div
                    className="ss-settings-row__meta ss-mono ss-truncate ss-artifact-row__command"
                    title={artifactCommandText(artifact)}
                  >
                    {artifactCommandSummary(artifact)}
                  </div>
                  {artifact.description && <p className="ss-artifact-row__description">{artifact.description}</p>}
                </div>
                <div className="ss-settings-row__actions">
                  <IconButton
                    size="sm"
                    label={`${artifact.name} 편집`}
                    icon={<Pencil size={13} aria-hidden />}
                    onClick={() => setEditing({ artifact })}
                  />
                  <IconButton
                    size="sm"
                    tone="danger"
                    label={`${artifact.name} 삭제`}
                    icon={<Trash size={13} aria-hidden />}
                    onClick={() => setDeleting(artifact)}
                  />
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {editing && (
        <ArtifactEditor
          projectId={activeProject.id}
          projectName={activeProject.name}
          artifact={editing.artifact}
          defaultEnvironmentId={activeTerminal?.vm_id == null && activeTerminal?.environment.available ? activeTerminal.environment.id : undefined}
          onSaved={(saved) => {
            artifacts.reload();
            notify.info(`실행 파일 '${saved.name}'을(를) ${editing.artifact ? "저장" : "등록"}했습니다.`);
          }}
          onClose={() => setEditing(null)}
        />
      )}

      {deleting && (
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
            artifacts.reload();
          }}
          onClose={() => setDeleting(null)}
        />
      )}
    </>
  );
}
