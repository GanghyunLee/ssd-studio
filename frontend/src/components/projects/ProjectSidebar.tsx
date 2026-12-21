import { Cpu, Plus, RotateCw, Settings, Snowflake, type LucideIcon } from "lucide-react";
import { useCallback, useId, useState } from "react";
import { useBootstrap } from "../../state/catalog";
import { useProjects } from "../../state/projects";
import { useShell } from "../layout/shellContext";
import { IconButton } from "../ui/Button";
import { AddProjectForm } from "./AddProjectForm";
import { ProjectTree } from "./ProjectTree";

export function ProjectSidebar({ hidden }: { hidden: boolean }) {
  const { projects } = useProjects();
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
          label="프로젝트 추가"
          icon={<Plus size={14} aria-hidden />}
          aria-expanded={adding}
          onClick={() => setAdding((value) => !value)}
        />
      </div>
      {adding && (
        <AddProjectForm
          onDone={(project) => {
            setAdding(false);
            if (project) setPendingProjectId(project.id);
          }}
        />
      )}
      <div className="ss-sidebar__scroll">
        <ProjectTree
          onAddProject={() => setAdding(true)}
          pendingProjectId={pendingProjectId}
          onPendingHandled={clearPending}
        />
        <RoadmapSection />
      </div>
      <UserFooter />
    </aside>
  );
}

/**
 * Homes for the planned features. They are placeholders on purpose: no fake content, only a
 * note that the feature does not exist yet. A real section replaces each once `/bootstrap`
 * reports the feature (none does today).
 */
function RoadmapSection() {
  const { features } = useBootstrap();
  const entries: { id: string; label: string; Icon: LucideIcon; note: string; enabled: boolean }[] = [
    {
      id: "freeze-dry",
      label: "SSD 프로파일 (동결건조)",
      Icon: Snowflake,
      note: "아직 구현되지 않았습니다. 실제 SSD 응답 수집과 프로파일 관리는 로드맵 4단계입니다.",
      enabled: features.freeze_dry,
    },
    {
      id: "vm",
      label: "가상 머신 (QEMU)",
      Icon: Cpu,
      note: "아직 구현되지 않았습니다. QEMU VM 관리와 Guest 터미널은 로드맵 5단계입니다.",
      enabled: features.vm,
    },
  ];
  const planned = entries.filter((entry) => !entry.enabled);
  if (planned.length === 0) return null;
  return (
    <section className="ss-roadmap" aria-label="예정 기능">
      <h2 className="ss-section-header__title ss-roadmap__title">예정 기능</h2>
      <ul>
        {planned.map((entry) => (
          <RoadmapEntry key={entry.id} label={entry.label} Icon={entry.Icon} note={entry.note} />
        ))}
      </ul>
    </section>
  );
}

function RoadmapEntry({ label, Icon, note }: { label: string; Icon: LucideIcon; note: string }) {
  const [open, setOpen] = useState(false);
  const noteId = useId();
  return (
    <li className="ss-roadmap__entry">
      <button
        type="button"
        className="ss-roadmap__button"
        aria-expanded={open}
        aria-controls={noteId}
        onClick={() => setOpen((value) => !value)}
      >
        <Icon size={14} aria-hidden />
        <span className="ss-truncate">{label}</span>{" "}
        <span className="ss-roadmap__badge">예정</span>
      </button>
      {open && (
        <p id={noteId} className="ss-roadmap__note">
          {note}
        </p>
      )}
    </li>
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
