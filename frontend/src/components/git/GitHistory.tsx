import { useEffect, useMemo, useState } from "react";
import { errorMessage, type Workspace } from "../../api";
import type { DiffSelection, GitCommit, GitDiff, GitStatus } from "../../api/git";
import { useApi } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import type { Run } from "./GitActions";

const colors = ["var(--ss-accent)", "var(--ss-warning)", "#9385ed", "#509ce9", "#e37e93"];
const x = (lane: number) => 9 + lane * 12;

// The active tips above the row become the parent tips below it. A shared
// parent coalesces its lanes, including when the first parent is already open.
function graph(commits: GitCommit[]) {
  let tips: string[] = [];
  return commits.map((commit) => {
    const incoming = tips;
    const lane = incoming.includes(commit.oid) ? incoming.indexOf(commit.oid) : incoming.length;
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
      <circle cx={x(lane)} cy="14" r="4" stroke={colors[lane % colors.length]} fill="var(--ss-bg)" />
    </svg>;
  });
}

export function GitHistory({ state, oid, select, more, limit }: {
  state: GitStatus; oid?: string; select: (oid: string) => void; more: () => void; limit: number;
}) {
  const [query, setQuery] = useState("");
  const rows = useMemo(() => graph(state.commits), [state.commits]);
  const labels = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const ref of state.refs) map.set(ref.oid, [...(map.get(ref.oid) ?? []), ref.name.replace(/^refs\/(heads|remotes|tags)\//, "")]);
    return map;
  }, [state.refs]);
  const filtered = state.commits.map((c, i) => ({ c, i, refs: labels.get(c.oid) ?? [] })).filter(({ c, refs }) =>
    [c.subject, c.author, c.oid, ...refs].join(" ").toLowerCase().includes(query.toLowerCase()));
  return <div className="gs-list">
    <input className="gs-filter" type="search" placeholder="불러온 커밋에서 메시지, 작성자, 참조, SHA 검색"
      aria-label="커밋 검색" value={query} onChange={(e) => setQuery(e.target.value)} />
    <div className="gs-scroll">
      {filtered.map(({ c, i, refs }) => <button className="gs-commit" key={c.oid} aria-pressed={oid === c.oid}
        onClick={() => select(c.oid)} title={c.subject + "\n" + c.author + " · " + c.date + "\n" + c.oid}>
        {!query && rows[i]}
        {c.oid === state.head && <b>HEAD</b>}
        {refs.length > 0 && <span className="gs-ref" title={refs.join(", ")}>{refs.join(" · ")}</span>}
        <span className="gs-grow">{c.subject}</span><span className="gs-author">{c.author}</span>
        <time>{c.date.slice(0, 10)}</time><code>{c.oid.slice(0, 7)}</code>
      </button>)}
      {!filtered.length && <div className="gs-empty">{query ? "검색 결과 없음" : "아직 커밋이 없습니다."}</div>}
      {state.more && (limit < 2000 ? <Button size="sm" variant="ghost" onClick={more}>이전 커밋 더 보기</Button>
        : <div className="gs-empty">최근 2,000개 커밋을 표시합니다.</div>)}
    </div>
  </div>;
}

export function GitPatch({ selection, workspace, repo, select, ask, busy, run, head, canChangeHead, showMerge }: {
  selection: DiffSelection; workspace: Workspace; repo: string[]; select: (s: DiffSelection) => void; ask: Run; busy: boolean; run: Run;
  head: string; canChangeHead: boolean; showMerge: boolean;
}) {
  const api = useApi();
  const [data, setData] = useState<GitDiff>();
  const [error, setError] = useState("");
  const { path, oid, kind } = selection;
  const { id, project_id } = workspace;
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void api.gitDiff(workspace, repo, { kind, path, oid }, signal).then(
      (d) => { if (!signal.aborted) setData(d); },
      (e) => { if (!signal.aborted) setError(errorMessage(e)); },
    );
    return () => controller.abort();
  }, [api, id, project_id, repo, kind, path, oid]);
  const lines = data?.patch.split("\n") ?? [];
  let hunkIndex = 0;
  let oldLine = 0;
  let newLine = 0;
  return <div className="gs-detail">
    <div className="gs-bar">
      <strong>{kind === "commit" ? "커밋" : kind === "stash" ? "Stash" : kind === "working" ? "작업 폴더" : "스테이징됨"}</strong>
      <code className="gs-grow" title={oid || path}>{oid?.slice(0, 10) || path}</code>
      {kind === "commit" && <>
        <Button size="sm" disabled={busy} onClick={() => ask("branch", "", oid)}>브랜치</Button>
        <Button size="sm" disabled={busy} onClick={() => ask("tag", "", oid)}>태그</Button>
        <Button size="sm" disabled={busy} onClick={() => ask("cherry-pick", oid)}>체리픽</Button>
        <Button size="sm" disabled={busy} onClick={() => ask("revert", oid)}>되돌리기</Button>
        {showMerge && <Button size="sm" disabled={busy || !canChangeHead || !oid || oid === head}
          onClick={() => ask("merge", oid)}>병합</Button>}
        <Button size="sm" disabled={busy || !canChangeHead || !oid} onClick={() => ask("reset", oid)}>리셋</Button>
      </>}
    </div>
    {error ? <div role="alert" className="gs-empty">{error}</div> : !data ? <div className="gs-empty">변경 읽는 중…</div> : <>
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
              {hunk && <button disabled={busy} className="gs-hunk" onClick={() =>
                run(kind === "staged" ? "unstage-hunk" : "stage-hunk", path, hunk)}>
                {kind === "staged" ? "구간 해제" : "구간 스테이징"}</button>}
              {line + "\n"}</span>;
          })}
            {lines.length > 10000 && "처음 10,000줄만 표시합니다."}</pre>
            : <div className="gs-empty">표시할 텍스트 차이가 없습니다.</div>}
        </div>
      </div>
    </>}
  </div>;
}
