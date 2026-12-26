import { useEffect, useState } from "react";
import { errorMessage, type Workspace } from "../../api";
import type { GitDiff, GitStatus } from "../../api/git";
import { useApi } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import type { Run } from "./GitActions";

export function GitMergeDialog({ workspace, repo, state, oid, onClose, run }: {
  workspace: Workspace; repo: string[]; state: GitStatus; oid: string; onClose: () => void; run: Run;
}) {
  const api = useApi();
  const [preview, setPreview] = useState<GitDiff>();
  const [error, setError] = useState("");
  const [path, setPath] = useState("");
  const base = state.head;
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void api.gitDiff(workspace, repo, { kind: "merge", base, oid }, signal).then(
      (data) => { if (!signal.aborted) setPreview(data); },
      (failure) => { if (!signal.aborted) setError(errorMessage(failure)); },
    );
    return () => controller.abort();
  }, [api, workspace, repo, base, oid]);

  const subject = state.commits.find((commit) => commit.oid === oid)?.subject || "제목 없는 커밋";
  const refs = state.refs.filter((ref) => ref.oid === oid)
    .map((ref) => ref.name.replace(/^refs\/(heads|remotes|tags)\//, ""));
  const commits = preview?.message ? preview.message.split("\n") : [];
  return <Dialog title="병합 미리보기" size="md" onClose={onClose}
    description="공통 조상부터 선택한 커밋까지 대상 쪽 변경을 보여줍니다. 실제 병합에서는 충돌이 생길 수 있습니다."
    footer={<><Button onClick={onClose}>취소</Button>
      <Button variant="primary" disabled={!commits.length} onClick={() => run("merge", oid)}>병합</Button></>}>
    <div className="gs-form gs-merge-preview">
      <div>병합할 커밋 · <strong>{subject}</strong> <code title={oid}>{oid.slice(0, 10)}</code>
        {refs.length > 0 && <div>{refs.join(" · ")}</div>}</div>
      <div>받는 쪽 · <strong>{state.branch || "분리된 HEAD"}</strong> <code title={base}>{base.slice(0, 10)}</code>
        <div><code>{state.root}</code></div></div>
      {error ? <div role="alert">{error}</div> : !preview ? <div role="status">병합 변경 범위 읽는 중…</div>
        : !commits.length ? <div>이미 포함된 커밋입니다.</div> : <>
          <section aria-label="들어오는 커밋">
            <strong>들어오는 커밋</strong>
            <ul>{commits.slice(0, 30).map((entry) => {
              const separator = entry.indexOf("\t");
              return <li key={entry.slice(0, separator)}>{entry.slice(separator + 1) || "제목 없는 커밋"}</li>;
            })}</ul>
            {commits.length > 30 && <small>최근 30개 커밋을 표시합니다.</small>}
          </section>
          {!!preview.files.length && <label>변경 파일 · {preview.files.length}
            <select value={path} onChange={(event) => setPath(event.target.value)}>
              <option value="">차이를 볼 파일 선택</option>
              {preview.files.map((file) => <option key={file} value={file}>{file}</option>)}
            </select>
          </label>}
          {path && <MergeFilePatch key={path} workspace={workspace} repo={repo} base={base} oid={oid} path={path} />}
        </>}
    </div>
  </Dialog>;
}

function MergeFilePatch({ workspace, repo, base, oid, path }: {
  workspace: Workspace; repo: string[]; base: string; oid: string; path: string;
}) {
  const api = useApi();
  const [patch, setPatch] = useState<string>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void api.gitDiff(workspace, repo, { kind: "merge", base, oid, path }, signal).then(
      (data) => { if (!signal.aborted) setPatch(data.patch); },
      (failure) => { if (!signal.aborted) setError(errorMessage(failure)); },
    );
    return () => controller.abort();
  }, [api, workspace, repo, base, oid, path]);
  if (error) return <div role="alert">{error}</div>;
  if (patch === undefined) return <div role="status">파일 차이 읽는 중…</div>;
  return patch ? <pre className="gs-merge-patch" tabIndex={0} aria-label="파일 차이">{patch}</pre>
    : <div>표시할 텍스트 차이가 없습니다.</div>;
}
