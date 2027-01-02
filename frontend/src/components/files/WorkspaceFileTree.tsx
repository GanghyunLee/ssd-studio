import { ChevronRight, File, Folder, FolderOpen, Link2Off, RotateCw } from "lucide-react";
import { memo, useEffect, useId, useMemo, useRef, useState } from "react";
import type { Workspace, WorkspaceFileEntry, WorkspaceFileGitStatus } from "../../api";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { basename } from "../paths";
import { IconButton } from "../ui/Button";
import { EmptyState, InlineError } from "../ui/Feedback";
import { contextMenuHandlers, MenuPopover, type MenuPoint } from "../ui/Menu";
import { LoadingBlock } from "../ui/Spinner";
import { usePathMenuSections } from "../usePathMenuSections";
import { WORKSPACE_ID, WORKSPACE_PATH } from "./fileDrop";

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
        {error != null && <InlineError title="Git 상태를 읽지 못했습니다" error={error} onRetry={reload} />}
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
          {data.entries.length === 0 && <p className="ss-file-tree__notice">빈 폴더</p>}
          <ul>
            {data.entries.map((entry) => {
              const selected = props.selectedPath;
              const inRow = entry.kind === "directory" ? selected?.startsWith(entry.path + "/") : selected === entry.path;
              return <TreeEntry key={entry.kind + ":" + entry.path} entry={entry} {...props} selectedPath={inRow ? selected : null} />;
            })}
          </ul>
          {data.truncated && <p className="ss-file-tree__notice">처음 5,000개만 표시</p>}
        </>
      )}
    </>
  );
}

const TreeEntry = memo(function TreeEntry({ entry, ...props }: DirectoryProps & { entry: WorkspaceFileEntry }) {
  const [expanded, setExpanded] = useState<boolean | null>(null);
  const [point, setPoint] = useState<MenuPoint | null>(null);
  const childrenId = useId();
  const rowRef = useRef<HTMLButtonElement>(null);
  const directory = entry.kind === "directory";
  const unsupported = entry.kind === "unsupported";
  const rowStyle = { paddingInlineStart: `min(${8 + props.depth * 16}px, 35%)` };
  const gitStatus = props.changes.get(entry.path) ?? (props.changedFolders.has(entry.path) ? "descendants" : undefined);
  const badge = gitStatus ? gitBadges[gitStatus] : undefined;
  const label = `${entry.path}${badge ? ` · ${badge.label}` : ""}`;
  const decoration = badge && <span className="ss-file-tree__git-badge" aria-hidden="true">{badge.symbol}</span>;

  function activate() {
    if (directory) {
      setExpanded(!expanded);
    } else if (!unsupported) {
      props.onOpen(entry.path);
    }
  }

  const FolderIcon = expanded ? FolderOpen : Folder;
  const FileIcon = unsupported ? Link2Off : File;
  return (
    <li>
      <button ref={rowRef} type="button" {...contextMenuHandlers(setPoint)}
        draggable={!unsupported}
        onDragStart={({ dataTransfer }) => {
          dataTransfer.effectAllowed = "copy";
          dataTransfer.setData(WORKSPACE_ID, props.workspace.id);
          dataTransfer.setData(WORKSPACE_PATH, entry.path);
        }}
        className={directory ? "ss-file-tree__row" : "ss-file-tree__row ss-file-tree__row--file"}
        style={rowStyle}
        data-git-status={gitStatus} aria-description={badge?.label}
        aria-expanded={directory ? !!expanded : undefined} aria-controls={expanded !== null ? childrenId : undefined}
        aria-current={!directory && props.selectedPath === entry.path ? "true" : undefined}
        data-contains-current={directory && !expanded && !!props.selectedPath || undefined}
        aria-disabled={unsupported || undefined}
        title={unsupported ? `${label} · 열 수 없는 항목` : label} onClick={activate}>
        {directory ? (
          <>
            <ChevronRight className="ss-file-tree__chevron" size={14} aria-hidden />
            <FolderIcon className="ss-file-tree__folder" size={15} aria-hidden />
          </>
        ) : <FileIcon size={14} aria-hidden />}
        <span className="ss-truncate">{entry.name}</span>
        {decoration}
      </button>
      {point && <FileMenu workspace={props.workspace} entry={entry} point={point} anchor={rowRef} onClose={() => setPoint(null)} />}
      {expanded !== null && (
        <div id={childrenId} hidden={!expanded}>
          <DirectoryContents {...props} path={entry.path} depth={props.depth + 1} />
        </div>
      )}
    </li>
  );
});

function FileMenu({ workspace, entry, point, anchor, onClose }: {
  workspace: Workspace;
  entry: WorkspaceFileEntry;
  point: MenuPoint;
  anchor: React.RefObject<HTMLButtonElement | null>;
  onClose: () => void;
}) {
  const id = useId();
  const getPathSections = usePathMenuSections({
    projectId: workspace.project_id, workspaceId: workspace.id, root: workspace.path,
    path: entry.path, available: entry.kind !== "unsupported",
  });
  return (
    <MenuPopover id={id} label={`${entry.path} 작업`} anchor={anchor} point={point} sections={getPathSections()}
      align="start" emptyText="항목이 없습니다." onClose={(refocus) => {
        onClose();
        if (refocus) anchor.current?.focus();
      }} />
  );
}
