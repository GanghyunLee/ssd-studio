import { ArrowDown, ArrowUp, Boxes, ChevronRight, Download, GitBranch, GitGraph, Layers, RefreshCw, Tag, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Group, Panel, Separator } from "react-resizable-panels";
import { errorMessage, type Workspace } from "../../api";
import type { DiffSelection, GitDiff, GitStatus } from "../../api/git";
import { useApi } from "../../state/StudioContext";
import { Button, IconButton } from "../ui/Button";
import { GitDialog, labels, type Request, type Run } from "./GitActions";
import { commitDrafts, GitChanges, indexChanges } from "./GitChanges";
import { GitHistory, GitPatch } from "./GitHistory";
import { GitMergeDialog } from "./GitMergeDialog";
import { GitReadCache } from "./gitReads";
import { startRead } from "../../state/startRead";
import { Branches, Stashes, Submodules, Tags } from "./GitRepositories";
import { RepositoryTabs } from "./RepositoryTabs";
import "../../styles/git.css";

const views = [
  ["history", "이력", GitGraph], ["tags", "태그", Tag],
  ["modules", "서브모듈", Boxes], ["stash", "Stash", Layers],
] as const;
type View = (typeof views)[number][0];
interface Props {
  workspace: Workspace | null;
  isGit: boolean;
  host: HTMLElement | null;
  active: boolean;
  sidebarCollapsed?: boolean;
  revealSidebar?: () => void;
}

interface Snapshot {
  data: GitStatus;
  refresh: number;
  time: Date;
}

function defaultCommit(state: GitStatus) {
  return state.head || state.commits[0]?.oid;
}

function diffKey(repo: string[], snapshot: Snapshot, selection: DiffSelection) {
  return JSON.stringify([repo, snapshot.data.version, snapshot.refresh, selection.kind, selection.path, selection.oid]);
}

export function GitWorkspace(props: Props) {
  // Keep the current Worktree mounted after the first visit, including pending reads.
  const [opened, setOpened] = useState(props.active);
  if (props.active && !opened) setOpened(true);
  if (!opened) return null;
  if (!props.workspace) return <div className="gs-empty">왼쪽에서 프로젝트와 Workspace를 선택하세요.</div>;
  return <GitSession {...props} workspace={props.workspace}
    key={JSON.stringify([props.workspace.project_id, props.workspace.id, props.isGit])} />;
}

function GitSession({ active, workspace, host, isGit, sidebarCollapsed, revealSidebar }: Props & { workspace: Workspace }) {
  const api = useApi();
  const [repo, setRepo] = useState<string[]>([]);
  const [overview, setOverview] = useState(false);
  const repoKey = JSON.stringify(repo);
  const [snapshots] = useState(() => new GitReadCache<Snapshot>());
  const [diffs] = useState(() => new GitReadCache<GitDiff>());
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const state = snapshot?.data ?? null;
  const search = useRef<HTMLInputElement>(null);
  const [focusBranches, setFocusBranches] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [limit, setLimit] = useState(150);
  const [query, setQuery] = useState("");
  const [view, setView] = useState<View>("history");
  const [selection, setSelection] = useState<DiffSelection | null>(null);
  const tabs = useRef(new Map<string, { view: View; query: string; limit: number; selection: DiffSelection | null }>());
  const [loading, setLoading] = useState(false);
  const [running, setRunning] = useState("");
  const [notice, setNotice] = useState<{ error: boolean; text: string }>();
  const [request, setRequest] = useState<Request | null>(null);
  const [drafts] = useState(commitDrafts);
  const draftKey = JSON.stringify([repo, state?.branch]);
  useEffect(() => () => {
    snapshots.clear();
    diffs.clear();
  }, [snapshots, diffs]);

  function reload() {
    snapshots.clear();
    diffs.clear();
    setLoading(true);
    setRefresh((v) => v + 1);
  }
  const busy = !!running || loading;
  const recovery = state?.operation === "merge-recovery";
  const { id, project_id: project } = workspace;

  async function readStatus(path: string[], count: number, signal: AbortSignal): Promise<Snapshot> {
    const data = await api.gitStatus(workspace, path, count, signal);
    return { data, refresh, time: new Date() };
  }

  async function preload(path: string[], phase: "status" | "diff") {
    const tab = tabs.current.get(JSON.stringify(path));
    const count = tab?.limit ?? 150;
    const key = JSON.stringify([path, count]);
    if (phase === "status") {
      await snapshots.preload(key, (signal) => readStatus(path, count, signal));
      return;
    }
    const saved = snapshots.get(key);
    if (!saved || (tab && tab.view !== "history")) return;
    const oid = defaultCommit(saved.data);
    if (!oid) return;
    const selection: DiffSelection = { kind: "commit", oid };
    await diffs.preload(diffKey(path, saved, selection), (signal) => api.gitDiff(workspace, path, selection, signal));
  }

  useEffect(() => {
    if (!isGit) return;
    const key = JSON.stringify([repo, limit]);
    if (!snapshots.get(key)) setLoading(true);
    return startRead(() => snapshots.read(key, (signal) => readStatus(repo, limit, signal)), (next) => {
      const { data } = next;
      setSnapshot(next);
      setSelection((s) => {
        if (!s || s.kind === "commit") return s;
        if (s.kind === "stash") return data.stashes.some((r) => r.oid === s.oid) ? s : null;
        const file = data.files.find((f) => f.path === s.path);
        return file ? { kind: file[s.kind] ? s.kind : file.working ? "working" : "staged", path: file.path } : null;
      });
      setLoading(false);
    }, (error) => {
      setNotice({ error: true, text: errorMessage(error) });
      setSnapshot(undefined);
      setLoading(false);
    });
  }, [api, id, project, repo, snapshots, limit, refresh, isGit]);

  useEffect(() => { if (!active) setRequest(null); }, [active]);
  useEffect(() => {
    if (!focusBranches || (active && sidebarCollapsed)) return;
    if (active) search.current?.select();
    setFocusBranches(false);
  }, [active, focusBranches, sidebarCollapsed]);

  function navigate(next: string[], manage = false) {
    if (running) return;
    setOverview(false);
    const nextKey = JSON.stringify(next);
    if (repoKey === nextKey) {
      if (manage) { setSelection(null); setView("modules"); }
      return;
    }
    tabs.current.set(repoKey, { view, query, limit, selection });
    const previous = tabs.current.get(nextKey);
    const cached = snapshots.get(JSON.stringify([next, previous?.limit ?? 150]));
    setSnapshot(cached);
    setLoading(!cached);
    setSelection(manage ? null : previous?.selection ?? null);
    setNotice(undefined);
    setLimit(previous?.limit ?? 150);
    setView(manage ? "modules" : previous?.view ?? "history");
    setQuery(previous?.query ?? "");
    setRepo([...next]);
  }
  const enter = (path: string) => navigate([...repo, path]);
  const ask: Run = (action, target = "", value = "") => setRequest({ action, target, value });
  const run: Run = (action, target = "", value = "") => {
    if (busy || recovery) return;
    setOverview(false);
    setRequest(null);
    setRunning(labels[action]);
    setNotice(undefined);
    void api.gitAction(workspace, repo, state?.version ?? "", action, target, value).then(({ output }) => {
      if (action === "switch" || action === "track" || action === "branch") {
        setView("history");
        setQuery("");
      }
      if (action === "commit" || action === "amend") drafts.set(draftKey, "");
      const indexOnly = ["stage", "unstage", "stage-hunk", "unstage-hunk", "stage-all", "unstage-all"].includes(action);
      if (output || !indexOnly) setNotice({ error: false, text: output || labels[action] + " 완료" });
      if (!["stage", "unstage", "stage-hunk", "unstage-hunk", "ours", "theirs"].includes(action)) setSelection(null);
    }, (error) => setNotice({ error: true, text: labels[action] + " 실패 · " + errorMessage(error) }))
      .finally(() => {
        setRunning("");
        if (isGit) reload();
      });
  };

  const defaultOid = view === "history" && state ? defaultCommit(state) : undefined;
  const current: DiffSelection | null = selection ?? (defaultOid ? { kind: "commit", oid: defaultOid } : null);
  const patchKey = current && snapshot ? diffKey(repo, snapshot, current) : "";
  const root = state?.root ?? workspace.path;
  const closeDialog = () => setRequest(null);
  const props = { ask, select: (s: DiffSelection) => { setOverview(false); setSelection(s); },
    busy: busy || recovery, readBusy: busy };
  const changes = useMemo(() => state && indexChanges(state), [state]);

  return <div className="gs">
    {isGit && <RepositoryTabs workspace={workspace} repo={repo} active={active}
      expanded={overview} setExpanded={setOverview} reload={reload}
      locked={!!running} refresh={refresh} navigate={navigate} preload={preload} />}
    <div id="gs-repository" className="gs-current" role="tabpanel" hidden={overview && isGit} aria-label={repo.join("/") || workspace.path}>
    <div className="gs-bar">
      <button className="gs-crumb" title={root} disabled={!!running} onClick={() => navigate([], !!repo.length)}>
        {workspace.path.split(/[\\/]/).pop() || workspace.path}</button>
      {state && !repo.length && root.replaceAll("/", "\\").toLowerCase() !== workspace.path.replaceAll("/", "\\").toLowerCase() &&
        <span className="gs-warn">작업 범위 · {root}</span>}
      {repo.map((path, i) => <span className="gs-row" key={i}><ChevronRight size={12} />
        <button className="gs-crumb" disabled={!!running} onClick={() => navigate(repo.slice(0, i + 1), i + 1 < repo.length)}>{path}</button></span>)}
      {state && <button className="gs-branch" onClick={() => {
        if (sidebarCollapsed) revealSidebar?.();
        setFocusBranches(true);
      }} title={"브랜치 검색 · " + (state.upstream || state.head)}>
        <GitBranch size={14} /> {state.branch || "HEAD " + state.head.slice(0, 8)}
        {state.upstream && <span>↑{state.ahead} ↓{state.behind}</span>}</button>}
      <div className="gs-grow" />
      {snapshot && <time className="gs-updated" title={"마지막 조회 · " + snapshot.time.toLocaleString() + " · 외부 변경은 새로 고침으로 반영"}>
        {snapshot.time.toLocaleTimeString("en-GB")} 조회</time>}
      {isGit && <IconButton label="Git 새로 고침" disabled={busy} icon={<RefreshCw size={15} />}
        onClick={() => { setNotice(undefined); reload(); }} />}
    </div>
    {recovery && <div className="gs-bar gs-warn">
      <strong>병합 인덱스 복구 필요 · 터미널에서 Git으로 복구를 완료하세요.</strong>
    </div>}
    {state && !recovery && <div className="gs-bar">
      <Button size="sm" icon={<GitBranch size={14} />} disabled={busy} onClick={() => ask("branch")}>브랜치 만들기</Button>
      <span className="gs-grow" title={state.upstream}>{state.upstream || (state.remotes.length ? "추적 대상 없음" : "")}</span>
      {state.remotes.length ? <>
        <Button size="sm" icon={<Download size={14} />} disabled={busy} onClick={() => ask("fetch")}>Fetch</Button>
        <Button size="sm" icon={<ArrowDown size={14} />} disabled={busy || !state.branch} onClick={() => ask("pull")}>Pull</Button>
        <Button size="sm" icon={<ArrowUp size={14} />} disabled={busy || !state.branch || !state.head} onClick={() => ask("push")}>Push</Button>
      </> : <Button size="sm" disabled={busy} onClick={() => ask("add-remote", "origin")}>원격 추가</Button>}
    </div>}
    {busy && <div className="gs-notice" role="status">
      <span>{running ? running + " 중…" : "저장소 읽는 중…"}</span>
    </div>}
    {notice && <div className="gs-notice" role={notice.error ? "alert" : "status"}>
      <span className="gs-grow">{notice.text}</span>
      {notice.error && !state && isGit && <Button size="sm" disabled={busy} onClick={() => {
        setNotice(undefined);
        reload();
      }}>다시 시도</Button>}
      <IconButton label="알림 닫기" icon={<X size={14} />} onClick={() => setNotice(undefined)} />
    </div>}
    {!isGit && <div className="gs-empty">Git 저장소 없음 · 복제에는 빈 폴더가 필요합니다.
      <div className="gs-row"><Button disabled={busy} onClick={() => ask("init")}>저장소 초기화</Button>
        <Button disabled={busy} onClick={() => ask("clone")}>복제</Button></div></div>}
    {state && changes && <>
      <div className="gs-views">
        {views.map(([id, label, Icon]) => <button key={id} aria-pressed={id === view}
          onClick={() => { if (view !== id) { setView(id); setSelection(null); } }}>
          <Icon size={14} />{label}
          {id === "modules" && <b className={changes.changed.length ? "gs-warn" : ""}>{changes.changed.length || state.modules.length}</b>}
          {id === "stash" && !!state.stashes.length && <b>{state.stashes.length}</b>}
        </button>)}
      </div>
      <Group orientation="vertical" className="gs-split">
        <Panel minSize={90} defaultSize="50%">
          {view === "history" && <GitHistory key={repoKey} state={state} busy={busy} ask={ask} oid={current?.oid} limit={limit}
            query={query} setQuery={setQuery} select={(oid) => setSelection({ kind: "commit", oid })}
            more={() => setLimit(Math.min(2000, limit + 150))} />}
          {view === "tags" && <Tags key={repoKey} state={state} {...props} />}
          {view === "modules" && <Submodules key={repoKey} state={state} changes={changes} {...props} run={run} enter={enter} />}
          {view === "stash" && <Stashes state={state} {...props} />}
        </Panel>
        {current && <>
          <Separator className="gs-divider" />
          <Panel minSize={85}>
            <GitPatch {...props} busy={busy} readOnly={recovery} run={run} cache={diffs} cacheKey={patchKey} key={patchKey}
              showMerge={view === "history"} head={state.head}
              canChangeHead={!!state.head && !state.operation && !changes.conflict}
              selection={current} workspace={workspace} repo={repo} />
          </Panel>
        </>}
      </Group>
    </>}
    </div>
    {host && createPortal(state && changes ? <Group orientation="vertical" className="gs-split gs-side">
      <Panel defaultSize="62%" minSize={275}>
        <GitChanges key={draftKey + state.head} {...props} state={state} run={run}
          name={repo.join("/") || workspace.path.split(/[\\/]/).pop() || root}
          enter={enter} changes={changes} drafts={drafts} draftKey={draftKey} selection={current} writing={!!running} />
      </Panel>
      <Separator className="gs-divider" />
      <Panel minSize={120}>
        <Branches key={repoKey} state={state} {...props} search={search} select={(s) => {
          setView("history");
          setQuery("");
          props.select(s);
        }} />
      </Panel>
    </Group> :
      <div className="gs-empty">{busy ? "저장소 읽는 중…" : "Git 저장소를 선택하세요."}</div>, host)}
    {active && request && (request.action === "merge" && !request.target.startsWith("refs/") && state
      ? <GitMergeDialog key={JSON.stringify([state.version, request.target])} workspace={workspace} repo={repo}
        state={state} oid={request.target} onClose={closeDialog} run={run} />
      : <GitDialog request={request} state={state} root={root} onClose={closeDialog} run={run} />)}
  </div>;
}
