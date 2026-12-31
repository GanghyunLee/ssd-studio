import { useEffect, useMemo, useRef, useState } from "react";
import type { Workspace } from "../../api";
import type { DiffSelection, GitCommit, GitDiff, GitRef, GitStatus } from "../../api/git";
import { useApi } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { InlineError } from "../ui/Feedback";
import type { Run } from "./GitActions";
import { type GitReadCache } from "./gitReads";
import { startRead } from "../../state/startRead";

const colors = ["var(--ss-accent)", "var(--ss-warning)", "#9385ed", "#509ce9", "#e37e93"];
const x = (lane: number) => 9 + lane * 12;

// The active tips above the row become the parent tips below it. A shared
// parent coalesces its lanes, including when the first parent is already open.
function graph(commits: GitCommit[]) {
  let tips: string[] = [];
  return commits.map((commit) => {
    const incoming = tips;
    const current = incoming.indexOf(commit.oid);
    const lane = current < 0 ? incoming.length : current;
    tips = incoming.filter((oid) => oid !== commit.oid);
    const added = commit.parents.filter((oid) => !tips.includes(oid));
    tips.splice(lane, 0, ...added);
    const outgoing = tips;
    const line = (a: number, b: number, key: string) =>
      <path key={key} d={`M${x(a)} 14 C${x(a)} 22 ${x(b)} 20 ${x(b)} 29`} stroke={colors[b % colors.length]} />;
    return <svg aria-hidden width={x(Math.max(incoming.length, outgoing.length, lane + 1))}
      height="28" fill="none" strokeWidth="1.6">
      {incoming.map((oid, i) => <g key={oid}>
        <path d={`M${x(i)} 0 V14`} stroke={colors[i % colors.length]} />
        {oid !== commit.oid && line(i, outgoing.indexOf(oid), oid)}
      </g>)}
      {commit.parents.map((parent) => line(lane, outgoing.indexOf(parent), parent))}
      <circle cx={x(lane)} cy="14" r="4" stroke={colors[lane % colors.length]}
        fill={commit.reachable_from_head ? colors[lane % colors.length] : "var(--ss-bg)"} />
    </svg>;
  });
}

export function GitHistory({ state, oid, select, more, limit, busy, ask, query, setQuery }: {
  state: GitStatus; oid?: string; select: (oid: string) => void; more: () => void; limit: number;
  busy: boolean; ask: Run; query: string; setQuery: (query: string) => void;
}) {
  const selected = useRef<HTMLDivElement>(null);
  useEffect(() => { selected.current?.scrollIntoView?.({ block: "nearest" }); }, [oid]);
  const rows = useMemo(() => graph(state.commits), [state.commits]);
  const outside = state.branch ? "현재 브랜치 이력에 포함되지 않은 커밋" : "현재 HEAD 이력에 포함되지 않은 커밋";
  const labels = useMemo(() => {
    const map = new Map<string, GitRef[]>();
    for (const ref of state.refs) {
      const list = map.get(ref.oid) ?? [];
      if (ref.name === "refs/heads/" + state.branch) list.unshift(ref);
      else list.push(ref);
      map.set(ref.oid, list);
    }
    return map;
  }, [state.refs, state.branch]);
  const filtered = useMemo(() => {
    const term = query.toLowerCase();
    const commits = state.commits.map((c, i) => ({ c, i, refs: labels.get(c.oid) ?? [] }));
    return term ? commits.filter(({ c, refs }) =>
      [c.subject, c.author, c.oid, ...refs.map((ref) => ref.name)].join(" ").toLowerCase().includes(term)) : commits;
  }, [state.commits, labels, query]);
  return <div className="gs-list">
    <input className="gs-filter" type="search" placeholder="커밋 필터 · 메시지, 작성자, 참조, SHA" title="불러온 커밋에서 검색"
      aria-label="커밋 검색" value={query} onChange={(e) => setQuery(e.target.value)} />
    <div className="gs-scroll">
      {filtered.map(({ c, i, refs }, index) => <div className="gs-commit" key={c.oid}
        ref={oid === c.oid ? selected : undefined} data-active={oid === c.oid}>
        {!query && rows[i]}
        {c.oid === state.head && <b>HEAD</b>}
        {!!refs.length && <span className="gs-refs" title={refs.map((r) => r.name).join(", ")}>
          {refs.slice(0, 2).map(({ name }) => {
            const short = name.replace(/^refs\/(heads|remotes|tags)\//, "");
            return name.startsWith("refs/heads/") && short !== state.branch
              ? <button key={name} className="gs-ref gs-switch" disabled={busy || state.operation === "merge-recovery"} title={short + " 브랜치로 전환"}
                aria-label={short + " 브랜치로 전환"} onClick={() => ask("switch", short)}>{short}</button>
              : <span key={name} className="gs-ref">{short}</span>;
          })}
          {refs.length > 2 && <small>+{refs.length - 2}</small>}
        </span>}
        <button className="gs-grow gs-commit-select" aria-pressed={oid === c.oid} onClick={() => select(c.oid)}
          data-reachable={c.reachable_from_head} aria-description={c.reachable_from_head ? undefined : outside}
          onKeyDown={(event) => {
            if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
            if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
            event.preventDefault();
            const row = event.currentTarget.parentElement;
            const down = event.key === "ArrowDown";
            const next = filtered[index + (down ? 1 : -1)];
            if (!next) return;
            select(next.c.oid);
            const sibling = down ? row?.nextElementSibling : row?.previousElementSibling;
            sibling?.querySelector<HTMLButtonElement>(".gs-commit-select")?.focus();
          }}
          title={[c.subject, ...(c.reachable_from_head ? [] : [outside]), c.author + " · " + c.date,
            c.oid, ...refs.map((r) => r.name)].join("\n")}>{c.subject}</button>
        <span className="gs-author">{c.author}</span>
        <time>{c.date.slice(0, 10)}</time><code>{c.oid.slice(0, 7)}</code>
      </div>)}
      {!filtered.length && <div className="gs-empty">{query ? "검색 결과 없음" : "커밋 없음"}</div>}
      {state.more && (limit < 2000 ? <Button size="sm" variant="ghost" disabled={busy} onClick={more}>이전 커밋 더 보기</Button>
        : <div className="gs-empty">최근 2,000개 커밋을 표시합니다.</div>)}
    </div>
  </div>;
}

export function GitPatch({ selection, workspace, repo, select, ask, busy, readOnly, run, head, canChangeHead, showMerge, cache, cacheKey }: {
  readOnly: boolean;
  selection: DiffSelection; workspace: Workspace; repo: string[]; select: (s: DiffSelection) => void; ask: Run; busy: boolean; run: Run;
  cache: GitReadCache<GitDiff>; cacheKey: string;
  head: string; canChangeHead: boolean; showMerge: boolean;
}) {
  const api = useApi();
  const [data, setData] = useState(() => cache.get(cacheKey));
  const [error, setError] = useState<unknown>(null);
  const [retry, setRetry] = useState(0);
  const { path, oid, kind } = selection;
  const { id, project_id } = workspace;
  useEffect(() => {
    // A completed action can clear the selection before the new HEAD arrives.
    if (data) {
      cache.touch(cacheKey);
      return;
    }
    if (busy) return;
    setError(null);
    return startRead(
      (signal) => cache.read(cacheKey, (s) => api.gitDiff(workspace, repo, { kind, path, oid }, s), signal),
      setData,
      (e) => setError(e),
    );
  }, [api, id, project_id, repo, kind, path, oid, cache, cacheKey, busy, data, retry]);
  const lines = useMemo(() => data?.patch.split("\n", 10001) ?? [], [data]);
  let hunkIndex = 0;
  let oldLine = 0;
  let newLine = 0;
  return <div className="gs-detail">
    <div className="gs-bar">
      <strong>{kind === "commit" ? "커밋" : kind === "stash" ? "Stash" : kind === "working" ? "작업 폴더" : "스테이징됨"}</strong>
      <code className="gs-grow" title={oid || path}>{oid?.slice(0, 10) || path}</code>
      {kind === "commit" && !readOnly && <>
        <Button size="sm" disabled={busy} onClick={() => ask("branch", "", oid)}>브랜치</Button>
        <Button size="sm" disabled={busy} aria-label="이 커밋에 태그 추가" onClick={() => ask("tag", "", oid)}>태그</Button>
        <Button size="sm" disabled={busy} onClick={() => ask("cherry-pick", oid)}>체리픽</Button>
        <Button size="sm" disabled={busy} onClick={() => ask("revert", oid)}>되돌리기</Button>
        {showMerge && <Button size="sm" disabled={busy || !canChangeHead || !oid || oid === head}
          onClick={() => ask("merge", oid)}>병합</Button>}
        <Button size="sm" disabled={busy || !canChangeHead || !oid} onClick={() => ask("reset", oid)}>리셋</Button>
      </>}
    </div>
    {error != null ? (
      <div className="gs-scroll">
        <InlineError title="변경분을 읽지 못했습니다" error={error}
          onRetry={busy ? undefined : () => setRetry((attempt) => attempt + 1)} />
      </div>
    ) : !data ? <div className="gs-empty">변경 읽는 중…</div> : <>
      {data.message && <div className="gs-message">{data.message}</div>}
      <div className="gs-diff">
        {!!data.files.length && <div className="gs-paths">
          {data.files.map((item) => <button key={item} title={item} aria-pressed={(path || data.files[0]) === item}
            onClick={() => select({ kind, oid, path: item })}>{item}</button>)}
        </div>}
        <div className="gs-scroll">
          {data.patch ? <pre>{lines.slice(0, 10000).map((line, i) => {
            const header = /^@@ -(\d+)(?:,\d+)? \+(\d+)/.exec(line);
            const hunk = header && data.hunks?.[hunkIndex++];
            if (header) {
              oldLine = Number(header[1]);
              newLine = Number(header[2]);
            } else if (line.startsWith("diff ")) oldLine = newLine = 0;
            const numbered = !header && (oldLine || newLine) && /^[ +\-]/.test(line);
            return <span key={i} data-op={line[0]}>
              <i>{numbered && line[0] !== "+" ? oldLine++ : ""}</i>
              <i>{numbered && line[0] !== "-" ? newLine++ : ""}</i>
              {hunk && <button disabled={busy || readOnly} className="gs-hunk" onClick={() =>
                run(kind === "staged" ? "unstage-hunk" : "stage-hunk", path, hunk)}>
                {kind === "staged" ? "구간 해제" : "구간 스테이징"}</button>}
              {line + "\n"}</span>;
          })}
            {lines.length > 10000 && "처음 10,000줄만 표시합니다."}</pre>
            : <div className="gs-empty">텍스트 차이 없음</div>}
        </div>
      </div>
    </>}
  </div>;
}
