import { AlertCircle, Boxes, GitBranch, ListTree, PackageOpen, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { errorMessage, type Workspace } from "../../api";
import type { GitRepository } from "../../api/git";
import { useApi } from "../../state/StudioContext";
import { IconButton } from "../ui/Button";

interface Props {
  workspace: Workspace;
  active: boolean;
  locked: boolean;
  refresh: number;
  expanded: boolean;
  setExpanded: (expanded: boolean) => void;
  reload: () => void;
  repo: string[];
  navigate: (repo: string[], manage?: boolean) => void;
}

function branch(row: GitRepository) {
  if (row.error) return "조회 오류";
  if (!row.initialized) return "미초기화";
  return row.branch || "HEAD " + row.head.slice(0, 7);
}

function tracking(row: GitRepository) {
  return row.upstream ? `↑${row.ahead} ↓${row.behind}` : "";
}

// Keep the leaf visible, adding parent folders only to distinguish namesakes.
function tabNames(paths: string[]) {
  const counts = new Map<string, number>();
  const suffixes = paths.map((path) => {
    const parts = path.split("/");
    return parts.map((_, i) => {
      const name = parts.slice(i).join("/");
      counts.set(name, (counts.get(name) ?? 0) + 1);
      return name;
    });
  });
  return suffixes.map((names) => names.reverse().find((name) => counts.get(name) === 1) ?? names[0]);
}

function details(row: GitRepository) {
  if (row.error) return row.error;
  if (!row.initialized) return "부모 저장소에서 초기화";
  const counts = [
    row.conflicts && `충돌 ${row.conflicts}`,
    row.working && `수정 ${row.working}`,
    row.untracked && `미추적 ${row.untracked}`,
    row.staged && `스테이징 ${row.staged}`,
    row.index && row.head !== row.index && "포인터 변경",
  ].filter(Boolean);
  return counts.join(" · ") || "변경 없음";
}

export function RepositoryTabs({ workspace, active, locked, refresh, repo, navigate, expanded, setExpanded, reload }: Props) {
  const api = useApi();
  const [rows, setRows] = useState<GitRepository[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState("");
  const [changedOnly, setChangedOnly] = useState(false);
  const strip = useRef<HTMLDivElement>(null);
  const root = workspace.path.split(/[\\/]/).pop() || workspace.path;
  const key = JSON.stringify(repo);
  const selected = rows.findIndex((row) => JSON.stringify(row.repo) === key);

  useEffect(() => {
    if (!active || locked) return;
    const controller = new AbortController();
    const { signal } = controller;
    setLoading(true);
    void api.gitRepositories(workspace, signal).then((result) => {
      if (signal.aborted) return;
      setRows(result);
      if (result.length < 2) setExpanded(false);
      setError("");
      setLoading(false);
    }, (reason) => {
      if (signal.aborted) return;
      setLoading(false);
      setError(errorMessage(reason));
    });
    return () => controller.abort();
  }, [active, locked, refresh, api, workspace.id, workspace.project_id, setExpanded]);

  useEffect(() => {
    if (active) strip.current?.querySelector('[aria-selected="true"]')?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [active, selected, key]);

  if (rows.length < 2 && !error) return null;
  const path = (row: GitRepository) => row.repo.join("/") || root;
  const names = tabNames(rows.map(path));
  function choose(row: GitRepository) {
    if (locked) return;
    setExpanded(false);
    if ((!row.initialized || row.error) && row.repo.length) {
      navigate(row.repo.slice(0, -1), true);
    } else if (JSON.stringify(row.repo) !== key) navigate(row.repo);
  }
  function move(event: KeyboardEvent<HTMLDivElement>) {
    const tabs = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'));
    const i = tabs.indexOf(event.target as HTMLButtonElement);
    if (i < 0) return;
    const destinations: Record<string, number> = {
      ArrowLeft: (i + tabs.length - 1) % tabs.length, ArrowRight: (i + 1) % tabs.length,
      Home: 0, End: tabs.length - 1,
    };
    const next = destinations[event.key];
    if (next === undefined) return;
    event.preventDefault();
    tabs[next]?.focus();
    tabs[next]?.click();
  }
  const changed = rows.filter((r) => r.changed || r.error || !r.initialized || r.ahead || r.behind ||
    (r.index && r.index !== r.head));
  const filtered = (changedOnly ? changed : rows).filter((r) =>
    (path(r) + " " + branch(r)).toLowerCase().includes(search.toLowerCase().trim()));
  return <>
    {error && <div className="gs-notice" role="alert"><span>저장소 목록 갱신 실패 · {error}</span></div>}
    {!!rows.length && <div className="gs-repos">
      <button className="gs-repo-toggle" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        <ListTree size={15} />전체 현황
        <small>{loading ? "갱신 중…" : `저장소 ${rows.length}`}</small>
      </button>
      <div className="gs-tabs" role="tablist" ref={strip} aria-label="Git 저장소" onKeyDown={move}>
        {rows.map((row, i) => {
          const unavailable = !!row.repo.length && (!row.initialized || !!row.error);
          const title = [path(row), branch(row), row.upstream, tracking(row), details(row)].filter(Boolean).join(" · ");
          const Icon = row.error ? AlertCircle : !row.initialized ? PackageOpen : row.repo.length ? Boxes : GitBranch;
          return <button role="tab" key={JSON.stringify(row.repo)} title={title} aria-label={title}
            aria-selected={i === selected} aria-controls="gs-repository" tabIndex={i === Math.max(0, selected) ? 0 : -1}
            disabled={locked || unavailable} onClick={() => choose(row)}>
            <span><Icon size={13} /><strong>{names[i]}</strong>
              {!!row.changed && <b data-conflict={!!row.conflicts}>{row.conflicts ? "!" : ""}{row.changed}</b>}</span>
            <small><span>{branch(row)}</span>{(row.ahead || row.behind) ? tracking(row) : ""}</small>
          </button>;
        })}
      </div>
    </div>}
    {expanded && rows.length > 1 && <section className="gs-overview" aria-label="전체 저장소 현황">
      <div className="gs-bar">
        <input type="search" aria-label="저장소 검색" placeholder="경로 또는 브랜치 검색" value={search}
          onChange={(e) => setSearch(e.target.value)} />
        <label><input type="checkbox" checked={changedOnly} onChange={(e) => setChangedOnly(e.target.checked)} />
          변경·확인 필요 {changed.length}</label>
        <IconButton label="전체 저장소 새로 고침" disabled={loading || locked} icon={<RefreshCw size={15} />} onClick={reload} />
      </div>
      <div className="gs-scroll">
        {filtered.map((row) => <button className="gs-overview-row" key={JSON.stringify(row.repo)}
          disabled={locked} aria-current={JSON.stringify(row.repo) === key} onClick={() => choose(row)}
          title={row.error || row.upstream || row.head}>
          <span style={{ paddingLeft: 10 * Math.min(row.repo.length, 6) }}>
            <strong>{row.repo.length ? "↳ " : ""}{path(row)}</strong>
            <small>{branch(row)} {tracking(row)}</small>
          </span>
          <span data-alert={!!(row.conflicts || row.error)}>{details(row)}</span>
        </button>)}
        {!filtered.length && <div className="gs-empty">조건에 맞는 저장소가 없습니다.</div>}
      </div>
    </section>}
  </>;
}
