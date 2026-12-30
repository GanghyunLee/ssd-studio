import { Cpu, KeyRound, ListChecks, Package, Plus, RefreshCw, RotateCw, SquarePlus, Upload } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import type { Artifact, ArtifactDeployInput, ArtifactDeployResult, Environment, Workspace } from "../../api";
import { useEnvironments, useRefreshEnvironments } from "../../state/catalog";
import { useProjects } from "../../state/projects";
import { useSelection } from "../../state/selection";
import type { Resource } from "../../state/useResource";
import { ArtifactEditor } from "../artifacts/ArtifactEditor";
import { DeployArtifactDialog } from "../artifacts/DeployArtifactDialog";
import { artifactCommandSummary } from "../artifacts/artifactText";
import { useShell } from "../layout/shellContext";
import { MenuButton, type MenuItem, type MenuSection } from "../ui/Menu";
import { Spinner } from "../ui/Spinner";
import { useNotify } from "../ui/Toasts";
import { groupEnvironments, LOCATION_META, unavailableReason } from "./environment";

function environmentItem(environment: Environment, onOpen: (environment: Environment) => void, opening = false, dev = false): MenuItem {
  const { Icon } = LOCATION_META[environment.location];
  const login = environment.kind === "ssh" && environment.openssh_only
    ? dev ? "기본 OpenSSH" : "기본 OpenSSH · 디스크 별도 인증"
    : undefined;
  return {
    id: environment.id,
    label: environment.label,
    description: opening ? "터미널 여는 중…" : environment.available
      ? [environment.detail, login].filter(Boolean).join(" · ") || undefined
      : unavailableReason(environment),
    icon: (
      <span className="ss-location-icon" data-location={environment.location}>
        <Icon size={14} aria-hidden />
      </span>
    ),
    disabled: opening || !environment.available,
    onSelect: () => onOpen(environment),
  };
}

function disabledRow(id: string, label: string): MenuItem {
  return { id, label, disabled: true, onSelect: () => {} };
}

/**
 * Menu row of one artifact: runs it right away. Disabled, with the reason, when its environment is
 * unavailable or no longer listed (only known once the environment list loaded).
 */
function artifactItem(
  artifact: Artifact,
  environments: ReadonlyMap<string, Environment> | undefined,
  onRun: (artifact: Artifact) => void,
): MenuItem {
  const environment = environments?.get(artifact.environment_id);
  const summary = artifactCommandSummary(artifact);
  let reason: string | null = null;
  if (environments && !environment) reason = `실행 환경이 목록에 없음 · ${artifact.environment_id}`;
  else if (environment && !environment.available) reason = unavailableReason(environment);
  const text = reason ?? `${environment?.label ?? artifact.environment_id} · ${summary}`;
  const location = environment?.location;
  const Icon = location ? LOCATION_META[location].Icon : Package;
  return {
    id: `artifact:${artifact.id}`,
    label: artifact.name,
    description: (
      <span className="ss-menu__line" title={text}>
        {text}
      </span>
    ),
    icon: (
      <span className="ss-location-icon" data-location={location}>
        <Icon size={14} aria-hidden />
      </span>
    ),
    disabled: reason !== null,
    onSelect: () => onRun(artifact),
  };
}

export interface NewTerminalMenuProps {
  dev?: boolean;
  openingWsl: ReadonlyMap<string, string>;
  onVm?: (create: boolean) => void;
  /** Opens a shell terminal in the environment. */
  onOpen: (environment: Environment) => void;
  /** Artifacts of the active project (`useArtifacts`). */
  artifacts: Resource<Artifact[]>;
  /** Runs an artifact in a new artifact terminal. */
  onRunArtifact: (artifact: Artifact) => void;
  onDeployArtifact: (artifact: Artifact, input: ArtifactDeployInput) => Promise<ArtifactDeployResult>;
}

/**
 * "+" of the tab strip: detected environments grouped by execution target, then the active
 * project's artifacts (architecture.md §9.2), then management.
 */
export function NewTerminalMenu({ dev, openingWsl, onVm, onOpen, artifacts, onRunArtifact, onDeployArtifact }: NewTerminalMenuProps) {
  const environments = useEnvironments();
  const refreshEnvironments = useRefreshEnvironments();
  const notify = useNotify();
  const { openSettings } = useShell();
  const { activeProject, activeTerminal, activeWorkspace } = useSelection(dev);
  const { projects } = useProjects();
  // The project the add dialog registers in, fixed when it opened.
  const [addingTo, setAddingTo] = useState<string | null>(null);
  const [deployingFrom, setDeployingFrom] = useState<Workspace | null>(null);
  const addingProject = addingTo === null ? null : (projects.data?.find((project) => project.id === addingTo) ?? null);
  const byId = useMemo(() => environments.data && new Map(environments.data.map(env => [env.id, env])),
    [environments.data]);
  function canDeploy(artifact: Artifact) {
    const env = byId?.get(artifact.environment_id);
    return artifact.kind === "program" && env && env.location !== "remote";
  }

  // The project was unregistered (here or elsewhere) while the dialog was open: close it.
  useEffect(() => {
    if (addingTo !== null && projects.data && !projects.data.some((project) => project.id === addingTo)) {
      setAddingTo(null);
    }
  }, [addingTo, projects.data]);

  function refresh() {
    refreshEnvironments().then(
      () => notify.info("실행 환경을 다시 탐지했습니다."),
      (error: unknown) => notify.error("실행 환경을 다시 탐지하지 못했습니다", error),
    );
  }

  function getSections() {
    const groups = groupEnvironments(environments.data ?? []);
    const sections: MenuSection[] = groups.filter((group) => group.location !== "remote").map((group) => ({
      id: group.location,
      label: group.label,
      items: group.environments.map((environment) => environmentItem(environment, onOpen, openingWsl.has(environment.id))),
    }));
    if (!environments.data && environments.status === "error") {
      sections.push({
        id: "error",
        items: [
          {
            id: "retry",
            label: "실행 환경을 불러오지 못했습니다",
            description: "다시 불러오기",
            icon: <RotateCw size={14} aria-hidden />,
            onSelect: environments.reload,
          },
        ],
      });
    } else if (!environments.data) {
      sections.push({
        id: "loading",
        items: [{ id: "loading", label: "실행 환경을 확인하는 중…", disabled: true, onSelect: () => {} }],
      });
    }
    const sshHosts = groups.find((group) => group.location === "remote")?.environments ?? [];
    const sshItems = sshHosts.map((environment) => environmentItem(environment, onOpen, false, dev));
    if (environments.data && sshItems.length === 0) {
      sshItems.push(disabledRow("no-ssh", "등록된 SSH 호스트가 없습니다"));
    }
    sshItems.push({
      id: "add-ssh-host",
      label: "SSH 호스트 추가…",
      icon: <SquarePlus size={14} aria-hidden />,
      onSelect: () => openSettings("ssh-add"),
    });
    sections.push({ id: "remote", label: LOCATION_META.remote.label, items: sshItems });
    if (onVm) sections.push({
      id: "vm", label: "가상 머신",
      items: [
        { id: "vm-open", label: "가상 머신 열기…", icon: <Cpu size={14} aria-hidden />, onSelect: () => onVm(false) },
        { id: "vm-create", label: "새 가상 머신…", icon: <SquarePlus size={14} aria-hidden />, onSelect: () => onVm(true) },
      ],
    });
    sections.push({
      id: "artifacts",
      label: activeProject ? `실행 파일 · ${activeProject.name}` : "실행 파일",
      items: artifactItems(),
    });
    sections.push({
      id: "manage",
      items: [
        {
          id: "refresh-environments",
          label: "실행 환경 다시 탐지",
          description: "새로 설치한 셸·WSL 배포판 찾기",
          icon: <RefreshCw size={14} aria-hidden />,
          onSelect: refresh,
        },
        {
          id: "ssh-hosts",
          label: "SSH 호스트 관리…",
          icon: <KeyRound size={14} aria-hidden />,
          onSelect: () => openSettings("ssh"),
        },
      ],
    });
    return sections;
  }

  function artifactItems(): MenuItem[] {
    if (!activeProject) return [disabledRow("no-project", "선택된 프로젝트가 없습니다")];
    const items: MenuItem[] = [];
    if (artifacts.data) {
      if (artifacts.data.length === 0) items.push(disabledRow("no-artifacts", "등록된 실행 파일이 없습니다"));
      for (const artifact of artifacts.data) items.push(artifactItem(artifact, byId, onRunArtifact));
    } else if (artifacts.status === "error") {
      items.push({
        id: "artifacts-retry",
        label: "실행 파일 목록을 불러오지 못했습니다",
        description: "다시 불러오기",
        icon: <RotateCw size={14} aria-hidden />,
        onSelect: artifacts.reload,
      });
    } else {
      items.push(disabledRow("artifacts-loading", "실행 파일 목록을 불러오는 중…"));
    }
    if (activeWorkspace && artifacts.data?.some(canDeploy)) {
      items.push({
        id: "deploy-artifact",
        label: "복사 후 실행…",
        icon: <Upload size={14} aria-hidden />,
        onSelect: () => setDeployingFrom(activeWorkspace),
      });
    }
    items.push(
      {
        id: "add-artifact",
        label: "실행 파일 추가…",
        icon: <SquarePlus size={14} aria-hidden />,
        onSelect: () => setAddingTo(activeProject.id),
      },
      {
        id: "manage-artifacts",
        label: "실행 파일 관리…",
        icon: <ListChecks size={14} aria-hidden />,
        onSelect: () => openSettings("artifacts"),
      },
    );
    return items;
  }

  return (
    <>
      <MenuButton label="새 터미널" className="ss-tabs__new" getSections={getSections} align="start">
        <Plus size={16} aria-hidden />
      </MenuButton>
      {openingWsl.size > 0 && (
        <span className="ss-tabs__opening" role="status">
          <Spinner size={12} />
          <span className="ss-truncate">WSL 터미널 여는 중… {[...openingWsl.values()].join(", ")}</span>
        </span>
      )}
      {addingProject && (
        <ArtifactEditor
          projectId={addingProject.id}
          projectName={addingProject.name}
          artifact={null}
          defaultEnvironmentId={activeTerminal?.vm_id == null && activeTerminal?.environment.available ? activeTerminal.environment.id : undefined}
          onSaved={artifacts.reload}
          onClose={() => setAddingTo(null)}
        />
      )}
      {deployingFrom && (
        <DeployArtifactDialog
          artifacts={(artifacts.data ?? []).filter((artifact) => artifact.project_id === deployingFrom.project_id && canDeploy(artifact))}
          workspace={deployingFrom}
          environments={environments.data ?? []}
          onDeploy={onDeployArtifact}
          onClose={() => setDeployingFrom(null)}
        />
      )}
    </>
  );
}
