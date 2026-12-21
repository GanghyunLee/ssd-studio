import { ChevronRight, File, Folder, FolderOpen, Link2Off, RotateCw } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { Workspace, WorkspaceFileEntry, WorkspaceFileGitStatus } from "../../api";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { basename } from "../paths";
import { IconButton } from "../ui/Button";
import { EmptyState, InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";

interface TreeProps {
  workspace: Workspace;
  selectedPath: string | null;
  changes: ReadonlyMap<string, WorkspaceFileGitStatus>;
  changedFolders: ReadonlySet<string>;
  onOpen: (path: string) => void;
}

const gitBadges = {
  untracked: { symbol: "U", label: "Git 미추적 파일" },
  added: { symbol: "A", label: "Git 추가됨" },
  modified: { symbol: "M", label: "Git 수정됨" },
  renamed: { symbol: "R", label: "Git 이름 변경됨" },
  deleted: { symbol: "D", label: "Git 삭제됨" },
  conflict: { symbol: "!", label: "Git 병합 충돌" },
  descendants: { symbol: "•", label: "Git 변경 파일이 있는 폴더" },
} satisfies Record<WorkspaceFileGitStatus | "descendants", { symbol: string; label: string }>;

export function WorkspaceFileTree({ workspace, visible, isGit, savedVersion, selectedPath, onOpen }: {
  workspace: Workspace | null;
  visible: boolean;
  isGit: boolean;
  savedVersion: number;
  selectedPath: string | null;
  onOpen: (path: string) => void;
}) {
  const api = useApi();
  const [visited, setVisited] = useState(visible);
  const [refresh, setRefresh] = useState(0);
  if (visible && !visited) setVisited(true);

  const gitWorkspace = visible && isGit ? workspace : null;
  const { data, error, reload } = useResource(gitWorkspace?.id ?? null, (signal) =>
    gitWorkspace ? api.getWorkspaceFileStatus(gitWorkspace.project_id, gitWorkspace.id, signal) : Promise.resolve([]));
  const lastSave = useRef(savedVersion);
  useEffect(() => {
    if (lastSave.current === savedVersion) return;
    lastSave.current = savedVersion;
    if (visible && isGit) reload();
  }, [isGit, reload, savedVersion, visible]);

  useEffect(() => {
    if (!gitWorkspace) return;
    window.addEventListener("focus", reload);
    return () => window.removeEventListener("focus", reload);
  }, [gitWorkspace, reload]);

  const { changes, changedFolders } = useMemo(() => {
    const changes = new Map<string, WorkspaceFileGitStatus>();
    const changedFolders = new Set<string>();
    for (const change of error == null ? data ?? [] : []) {
      changes.set(change.path, change.status);
      for (let end = change.path.lastIndexOf("/"); end > 0; end = change.path.lastIndexOf("/", end - 1)) {
        const folder = change.path.slice(0, end);
        if (changedFolders.has(folder)) break;
        changedFolders.add(folder);
      }
    }
    return { changes, changedFolders };
  }, [data, error]);

  if (!workspace) {
    return <EmptyState icon={<FolderOpen size={18} aria-hidden />} title="Workspace를 선택하세요" />;
  }

  return (
    <aside className="ss-file-tree" aria-label="Workspace 파일 구조">
      <header className="ss-file-tree__bar">
        <FolderOpen size={16} aria-hidden />
        <h2 className="ss-truncate" title={workspace.path}>{basename(workspace.path) || workspace.path}</h2>
        <IconButton size="sm" label="파일 트리 새로 고침" icon={<RotateCw size={14} aria-hidden />}
          onClick={() => {
            setRefresh((value) => value + 1);
            if (isGit) reload();
          }} />
      </header>
      <div className="ss-file-tree__body">
        {error != null && <p className="ss-file-tree__notice">Git 상태를 불러오지 못했습니다</p>}
        {visited && <DirectoryContents workspace={workspace} selectedPath={selectedPath} onOpen={onOpen}
          changes={changes} changedFolders={changedFolders} path="" depth={0} refresh={refresh} />}
      </div>
    </aside>
  );
}

interface DirectoryProps extends TreeProps {
  depth: number;
  refresh: number;
}

function DirectoryContents({ path, ...props }: DirectoryProps & { path: string }) {
  const { workspace, refresh } = props;
  const api = useApi();
  const { data, error, status, reload } = useResource(path, (signal) =>
    api.listWorkspaceFiles(workspace.project_id, workspace.id, path, signal));
  const refreshed = useRef(refresh);
  useEffect(() => {
    if (refreshed.current === refresh) return;
    refreshed.current = refresh;
    reload();
  }, [refresh, reload]);

  return (
    <>
      {error != null && <InlineError title="폴더를 읽지 못했습니다" error={error} onRetry={reload} />}
      {status === "loading" && <LoadingBlock>폴더를 읽는 중…</LoadingBlock>}
      {data && (
        <>
          {data.entries.length === 0 && <p className="ss-file-tree__notice">빈 폴더입니다</p>}
          <ul>
            {data.entries.map((entry) => <TreeEntry key={entry.path} entry={entry} {...props} />)}
          </ul>
          {data.truncated && <p className="ss-file-tree__notice">항목이 너무 많아 처음 5,000개만 표시합니다</p>}
        </>
      )}
    </>
  );
}

function TreeEntry({ entry, ...props }: DirectoryProps & { entry: WorkspaceFileEntry }) {
  const [expanded, setExpanded] = useState(false);
  const [visited, setVisited] = useState(false);
  const childrenId = useId();
  const rowStyle = { paddingInlineStart: `${8 + props.depth * 16}px` };
  const gitStatus = props.changes.get(entry.path) ?? (props.changedFolders.has(entry.path) ? "descendants" : undefined);
  const badge = gitStatus ? gitBadges[gitStatus] : undefined;
  const label = `${entry.path}${badge ? ` · ${badge.label}` : ""}`;
  const decoration = badge && <span className="ss-file-tree__git-badge" aria-hidden="true">{badge.symbol}</span>;

  if (entry.kind === "directory") {
    const Icon = expanded ? FolderOpen : Folder;
    return (
      <li>
        <button type="button" className="ss-file-tree__row" style={rowStyle} title={label}
          data-git-status={gitStatus} aria-description={badge?.label}
          aria-expanded={expanded} aria-controls={visited ? childrenId : undefined}
          onClick={() => { setVisited(true); setExpanded(!expanded); }}>
          <ChevronRight className="ss-file-tree__chevron" size={14} aria-hidden />
          <Icon className="ss-file-tree__folder" size={15} aria-hidden />
          <span className="ss-truncate">{entry.name}</span>
          {decoration}
        </button>
        {visited && (
          <div id={childrenId} hidden={!expanded}>
            <DirectoryContents {...props} path={entry.path} depth={props.depth + 1} />
          </div>
        )}
      </li>
    );
  }

  const unsupported = entry.kind === "unsupported";
  const Icon = unsupported ? Link2Off : File;
  return (
    <li>
      <button type="button" className="ss-file-tree__row ss-file-tree__row--file" style={rowStyle}
        data-git-status={gitStatus} aria-description={badge?.label}
        aria-current={props.selectedPath === entry.path ? "true" : undefined} disabled={unsupported}
        title={unsupported ? `${label} · 열 수 없는 항목` : label} onClick={() => props.onOpen(entry.path)}>
        <Icon size={14} aria-hidden />
        <span className="ss-truncate">{entry.name}</span>
        {decoration}
      </button>
    </li>
  );
}
