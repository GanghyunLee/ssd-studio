import { ArrowDown, ArrowUp, Boxes, ChevronRight, Download, GitBranch, GitGraph, Layers, RefreshCw, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Group, Panel, Separator } from "react-resizable-panels";
import { errorMessage, type Workspace } from "../../api";
import type { DiffSelection, GitStatus } from "../../api/git";
import { useApi } from "../../state/StudioContext";
import { Button, IconButton } from "../ui/Button";
import { GitDialog, labels, type Request, type Run } from "./GitActions";
import { GitChanges } from "./GitChanges";
import { GitHistory, GitPatch } from "./GitHistory";
import { GitMergeDialog } from "./GitMergeDialog";
import { References, Stashes, Submodules } from "./GitRepositories";
import { RepositoryTabs } from "./RepositoryTabs";
import "../../styles/git.css";

const views = [
  ["history", "이력", GitGraph], ["refs", "브랜치·태그", GitBranch],
  ["modules", "서브모듈", Boxes], ["stash", "Stash", Layers],
] as const;
type View = (typeof views)[number][0];
interface Props {
  workspace: Workspace | null;
  isGit: boolean;
  host: HTMLElement | null;
  active: boolean;
}

export function GitWorkspace({ active, workspace, host, isGit }: Props) {
  const api = useApi();
  const [repo, setRepo] = useState<string[]>([]);
  const [overview, setOverview] = useState(false);
  const [state, setState] = useState<GitStatus | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [limit, setLimit] = useState(150);
  const [view, setView] = useState<View>("history");
  const [selection, setSelection] = useState<DiffSelection | null>(null);
  const tabs = useRef(new Map<string, { view: View; limit: number; selection: DiffSelection | null }>());
  const [loading, setLoading] = useState(false);
  const [running, setRunning] = useState("");
  const [notice, setNotice] = useState<{ error: boolean; text: string }>();
  const [request, setRequest] = useState<Request | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const draftKey = JSON.stringify([repo, state?.branch]);
  const draft = drafts[draftKey] ?? "";
  const onDraft = (text: string) => setDrafts((old) => ({ ...old, [draftKey]: text }));
  const reload = () => setRefresh((v) => v + 1);
  const busy = !!running || loading;
  const id = workspace?.id;
  const project = workspace?.project_id;

  useEffect(() => {
    if (!active || !workspace || !isGit || running) return;
    const controller = new AbortController();
    const { signal } = controller;
    setLoading(true);
    void api.gitStatus(workspace, repo, limit, signal).then((data) => {
      if (signal.aborted) return;
      setState(data);
      setSelection((s) => {
        if (!s || s.kind === "commit") return s;
        if (s.kind === "stash") return data.stashes.some((r) => r.oid === s.oid) ? s : null;
        const file = data.files.find((f) => f.path === s.path);
        return file ? { kind: file[s.kind] ? s.kind : file.working ? "working" : "staged", path: file.path } : null;
      });
      setLoading(false);
    }, (error) => {
      if (signal.aborted) return;
      setNotice({ error: true, text: errorMessage(error) });
      setState(null);
      setLoading(false);
    });
    return () => controller.abort();
  }, [api, active, id, project, repo, limit, refresh, running, isGit]);

  useEffect(() => {
    if (!active || busy || request) return;
    window.addEventListener("focus", reload);
    return () => window.removeEventListener("focus", reload);
  }, [active, busy, request]);
  useEffect(() => { if (!active) setRequest(null); }, [active]);

  if (!workspace) return <div className="gs-empty">왼쪽에서 프로젝트와 Workspace를 선택하세요.</div>;

  function navigate(next: string[], manage = false) {
    if (running) return;
    setOverview(false);
    tabs.current.set(JSON.stringify(repo), { view, limit, selection });
    const previous = tabs.current.get(JSON.stringify(next));
    setSelection(manage ? null : previous?.selection ?? null);
    setState(null);
    setNotice(undefined);
    setLimit(previous?.limit ?? 150);
    setView(manage ? "modules" : previous?.view ?? "history");
    setRepo([...next]);
  }
  const enter = (path: string) => navigate([...repo, path]);
  const ask: Run = (action, target = "", value = "") => setRequest({ action, target, value });
  const run: Run = (action, target = "", value = "") => {
    if (busy) return;
    setOverview(false);
    setRequest(null);
    setRunning(labels[action]);
    setNotice(undefined);
    void api.gitAction(workspace, repo, state?.version ?? "", action, target, value).then(({ output }) => {
      if (action === "commit" || action === "amend") onDraft("");
      setNotice({ error: false, text: output || labels[action] + " 완료" });
      if (!["stage", "unstage", "stage-hunk", "unstage-hunk", "ours", "theirs"].includes(action)) setSelection(null);
    }, (error) => setNotice({ error: true, text: errorMessage(error) }))
      .finally(() => setRunning(""));
  };

  const defaultOid = view === "history" ? state?.commits[0]?.oid : undefined;
  const current: DiffSelection | null = selection ?? (defaultOid ? { kind: "commit", oid: defaultOid } : null);
  const root = state?.root ?? workspace.path;
  const closeDialog = () => setRequest(null);
  const props = { ask, select: (s: DiffSelection) => { setOverview(false); setSelection(s); }, busy };
  const changes = state?.modules.filter((m) => m.dirty || m.index !== m.head ||
    state.files.some((f) => f.path === m.path && f.staged)).length ?? 0;

  return <div className="gs">
    {isGit && <RepositoryTabs workspace={workspace} repo={repo} active={active}
      expanded={overview} setExpanded={setOverview} reload={reload}
      locked={!!running} refresh={refresh} navigate={navigate} />}
    <div id="gs-repository" className="gs-current" role="tabpanel" hidden={overview && isGit} aria-label={repo.join("/") || workspace.path}>
    <div className="gs-bar">
      <button className="gs-crumb" title={root} disabled={!!running} onClick={() => navigate([], !!repo.length)}>
        {workspace.path.split(/[\\/]/).pop() || workspace.path}</button>
      {state && !repo.length && root.replaceAll("/", "\\").toLowerCase() !== workspace.path.replaceAll("/", "\\").toLowerCase() &&
        <span className="gs-warn">작업 범위 · {root}</span>}
      {repo.map((path, i) => <span className="gs-row" key={i}><ChevronRight size={12} />
        <button className="gs-crumb" disabled={!!running} onClick={() => navigate(repo.slice(0, i + 1), i + 1 < repo.length)}>{path}</button></span>)}
      {state && <button className="gs-branch" onClick={() => { setView("refs"); setSelection(null); }} title={state.upstream || state.head}>
        <GitBranch size={14} /> {state.branch || "HEAD " + state.head.slice(0, 8)}
        {state.upstream && <span>↑{state.ahead} ↓{state.behind}</span>}</button>}
      <div className="gs-grow" />
      {isGit && <IconButton label="Git 새로 고침" disabled={busy} icon={<RefreshCw size={15} />}
        onClick={() => { setNotice(undefined); reload(); }} />}
    </div>
    {state && <div className="gs-bar">
      <Button size="sm" icon={<GitBranch size={14} />} disabled={busy} onClick={() => ask("branch")}>브랜치 만들기</Button>
      <span className="gs-grow">{state.upstream || (state.remotes.length ? "추적 대상 없음" : "")}</span>
      {state.remotes.length ? <>
        <Button size="sm" icon={<Download size={14} />} disabled={busy} onClick={() => ask("fetch")}>Fetch</Button>
        <Button size="sm" icon={<ArrowDown size={14} />} disabled={busy || !state.branch} onClick={() => ask("pull")}>Pull</Button>
        <Button size="sm" icon={<ArrowUp size={14} />} disabled={busy || !state.branch || !state.head} onClick={() => ask("push")}>Push</Button>
      </> : <Button size="sm" disabled={busy} onClick={() => ask("add-remote", "origin")}>원격 추가</Button>}
    </div>}
    {(busy || notice) && <div className="gs-notice" role={notice?.error ? "alert" : "status"}>
      <span>{running ? running + " 진행 중…" : notice?.text || "저장소 읽는 중…"}</span>
      {notice && <IconButton label="알림 닫기" icon={<X size={14} />} onClick={() => setNotice(undefined)} />}
    </div>}
    {!isGit && <div className="gs-empty">이 폴더에 Git 저장소를 만들거나 빈 폴더로 복제하세요.
      <div className="gs-row"><Button disabled={busy} onClick={() => ask("init")}>저장소 초기화</Button>
        <Button disabled={busy} onClick={() => ask("clone")}>복제</Button></div></div>}
    {state && <>
      <div className="gs-views">
        {views.map(([id, label, Icon]) => <button key={id} aria-pressed={id === view}
          onClick={() => { setView(id); setSelection(null); }}>
          <Icon size={14} />{label}
          {id === "modules" && <b className={changes ? "gs-warn" : ""}>{changes || state.modules.length}</b>}
          {id === "stash" && !!state.stashes.length && <b>{state.stashes.length}</b>}
        </button>)}
      </div>
      <Group orientation="vertical" className="gs-split">
        <Panel minSize={90} defaultSize="50%">
          {view === "history" && <GitHistory state={state} oid={current?.oid} limit={limit}
            select={(oid) => setSelection({ kind: "commit", oid })} more={() => setLimit(Math.min(2000, limit + 150))} />}
          {view === "refs" && <References state={state} {...props} />}
          {view === "modules" && <Submodules state={state} {...props} run={run} enter={enter} />}
          {view === "stash" && <Stashes state={state} {...props} />}
        </Panel>
        {current && <>
          <Separator className="gs-divider" />
          <Panel minSize={85}>
            {active && <GitPatch {...props} run={run} key={JSON.stringify([current, state.version, refresh])}
              showMerge={view === "history"} head={state.head}
              canChangeHead={!!state.head && !state.operation && !state.files.some((file) => file.conflict)}
              selection={current} workspace={workspace} repo={repo} />}
          </Panel>
        </>}
      </Group>
    </>}
    </div>
    {host && createPortal(state ? <GitChanges key={draftKey + state.head} {...props} state={state} run={run}
      name={repo.join("/") || workspace.path.split(/[\\/]/).pop() || root}
      enter={enter} draft={draft} onDraft={onDraft} selection={current} writing={!!running} /> :
      <div className="gs-empty">{busy ? "저장소 읽는 중…" : "Git 저장소를 선택하세요."}</div>, host)}
    {active && request && (request.action === "merge" && !request.target.startsWith("refs/") && state
      ? <GitMergeDialog key={JSON.stringify([state.version, request.target])} workspace={workspace} repo={repo}
        state={state} oid={request.target} onClose={closeDialog} run={run} />
      : <GitDialog request={request} state={state} root={root} onClose={closeDialog} run={run} />)}
  </div>;
}
