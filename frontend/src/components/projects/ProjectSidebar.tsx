import { Plus, RotateCw, Settings, X } from "lucide-react";
import { useCallback, useRef, useState } from "react";
import { useBootstrap } from "../../state/catalog";
import { useProjects } from "../../state/projects";
import { useShell } from "../layout/shellContext";
import { IconButton } from "../ui/Button";
import { AddProjectForm } from "./AddProjectForm";
import { ProjectTree } from "./ProjectTree";

export function ProjectSidebar({ hidden }: { hidden: boolean }) {
  const { projects } = useProjects();
  const addButton = useRef<HTMLButtonElement>(null);
  const [adding, setAdding] = useState(false);
  const [pendingProjectId, setPendingProjectId] = useState<string | null>(null);
  const clearPending = useCallback(() => setPendingProjectId(null), []);

  return (
    <aside className="ss-sidebar" aria-label="프로젝트" hidden={hidden}>
      <div className="ss-section-header">
        <h2 className="ss-section-header__title">프로젝트</h2>
        <IconButton
          size="sm"
          label="프로젝트 상태 새로고침"
          icon={<RotateCw size={14} aria-hidden />}
          onClick={projects.reload}
        />
        <IconButton
          size="sm"
          ref={addButton}
          label={adding ? "프로젝트 추가 닫기" : "프로젝트 추가"}
          icon={adding ? <X size={14} aria-hidden /> : <Plus size={14} aria-hidden />}
          aria-expanded={adding}
          onClick={() => setAdding((value) => !value)}
        />
      </div>
      {adding && (
        <AddProjectForm
          onDone={(project) => {
            setAdding(false);
            addButton.current?.focus();
            if (project) setPendingProjectId(project.id);
          }}
        />
      )}
      <div className="ss-sidebar__scroll">
        {(!adding || projects.data?.length !== 0 || projects.error != null) && (
          <ProjectTree
            onAddProject={() => setAdding(true)}
            pendingProjectId={pendingProjectId}
            onPendingHandled={clearPending}
          />
        )}
      </div>
      <UserFooter />
    </aside>
  );
}

/** "Alex Kim" → "AK", "alex.kim" → "AK", "홍길동" → "홍". */
export function initials(name: string): string {
  const trimmed = name.trim();
  if (!trimmed) return "?";
  if (/^[ㄱ-힝]/.test(trimmed)) return trimmed.charAt(0);
  const words = trimmed.split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  const letters = words.slice(0, 2).map((word) => word.charAt(0).toUpperCase());
  return letters.join("") || trimmed.charAt(0).toUpperCase();
}

function UserFooter() {
  const { user, host } = useBootstrap();
  const { openSettings } = useShell();
  return (
    <footer className="ss-user">
      <span className="ss-user__avatar" aria-hidden>
        {initials(user.name)}
      </span>
      <div className="ss-user__text">
        <span className="ss-user__name ss-truncate" title={user.name}>
          {user.name}
        </span>
        <span className="ss-user__host ss-truncate" title={`${host.hostname} · ${host.os}`}>
          {host.hostname} · {host.os}
        </span>
      </div>
      <IconButton label="설정" icon={<Settings size={16} aria-hidden />} onClick={() => openSettings("general")} />
    </footer>
  );
}
