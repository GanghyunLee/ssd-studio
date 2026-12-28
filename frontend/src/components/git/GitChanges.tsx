import { Check, FileDiff, Minus, Plus, Undo2 } from "lucide-react";
import { useState } from "react";
import type { DiffSelection, GitStatus } from "../../api/git";
import { Button, IconButton } from "../ui/Button";
import type { Run } from "./GitActions";

interface Props {
  name: string;
  state: GitStatus;
  selection: DiffSelection | null;
  select: (selection: DiffSelection) => void;
  run: Run;
  ask: Run;
  enter: (path: string) => void;
  draft: string;
  onDraft: (value: string) => void;
  busy: boolean;
  writing: boolean;
}

export function GitChanges({ name, state, selection, select, run, ask, enter, draft, onDraft, busy, writing }: Props) {
  const [amend, setAmend] = useState(false);
  const [filter, setFilter] = useState("");
  const conflict = state.files.some((file) => file.conflict);
  const staged = state.files.filter((file) => file.staged).length;
  const allowed = !!draft.trim() && !conflict && !busy && (amend || staged > 0) && !state.operation;
  function commit() {
    if (allowed) (amend ? ask : run)(amend ? "amend" : "commit", "", draft);
  }
  return <div className="gs-changes">
    <div className="gs-bar"><FileDiff size={16} /><strong>변경 사항</strong>
      <span className="gs-grow" title={state.root}>{name} · {state.branch || "분리된 HEAD"}</span>
      <Button size="sm" disabled={busy || conflict || !state.files.length} onClick={() => ask("stash")}>Stash</Button>
    </div>
    {state.operation && <div className="gs-bar gs-warn">
      <strong className="gs-grow">{state.operation === "sequencer" ? "체리픽·되돌리기" : state.operation} 진행 중</strong>
      {state.operation !== "sequencer" && <>
        <Button size="sm" disabled={busy} onClick={() => ask("abort")}>중단</Button>
        <Button size="sm" disabled={busy || conflict} onClick={() => ask("continue")}>계속</Button>
      </>}
    </div>}
    <input className="gs-filter" type="search" placeholder="파일 필터" aria-label="파일 필터" value={filter} onChange={(e) => setFilter(e.target.value)} />
    <div className="gs-scroll">
      {(["working", "staged"] as const).map((kind) => {
        const work = kind === "working";
        const files = state.files.filter((file) => file[kind]);
        const visible = files.filter((file) => file.path.toLowerCase().includes(filter.toLowerCase()));
        return <section key={kind}>
          <div className="gs-section">
            <strong className="gs-grow">{work ? "작업 폴더" : "스테이징됨"} · {filter && visible.length + "/"}{files.length}</strong>
            <Button size="sm" variant="ghost" disabled={busy || conflict || !files.length || !!filter}
              title={filter ? "전체 적용 전 파일 필터를 지우세요." : undefined}
              onClick={() => run(work ? "stage-all" : "unstage-all")}>{work ? "모두 스테이징" : "모두 해제"}</Button>
          </div>
          {visible.length === 0 && <div className="gs-empty">{filter ? "일치하는 파일 없음" : work ? "미반영 변경 없음" : "스테이징한 파일 없음"}</div>}
          {visible.map((file) => {
            const module = state.modules.find((item) => item.path === file.path);
            const internalOnly = work && module?.dirty && module.index === module.head;
            const active = selection?.path === file.path && selection.kind === kind;
            return <div key={file.path} className="gs-file" data-active={active}>
              <button className="gs-pick" title={file.path} aria-pressed={active}
                onClick={() => select({ kind, path: file.path })}>
                <b data-code={file[kind]}>{file[kind]}</b><span className="gs-grow">{file.path}</span>
              </button>
              {module?.head && <Button size="sm" variant="ghost" onClick={() => enter(file.path)} disabled={busy}>
                {module.dirty ? "내부 변경" : "모듈 열기"}</Button>}
              {work && !file.sub && (file.conflict ? <>
                <Button size="sm" disabled={busy} onClick={() => ask("ours", file.path)}>현재</Button>
                <Button size="sm" disabled={busy} onClick={() => ask("theirs", file.path)}>상대</Button>
              </> : ["M", "D"].includes(file.working) &&
                <IconButton size="sm" label={file.path + " 변경 버리기"} disabled={busy} icon={<Undo2 size={14} />}
                  onClick={() => ask("discard", file.path)} />)}
              <IconButton size="sm" label={file.path + (work ? " 스테이징" : " 스테이징 해제")}
                icon={work ? <Plus size={15} /> : <Minus size={15} />} disabled={busy || !!internalOnly || file.path.endsWith("/")}
                onClick={() => run(work ? "stage" : "unstage", file.path)} />
            </div>;
          })}
        </section>;
      })}
    </div>
    <div className="gs-compose">
      {conflict && <span className="gs-warn">충돌 파일을 해결한 뒤 + 버튼으로 스테이징하세요.</span>}
      {!state.branch && <span className="gs-warn">HEAD가 분리돼 있습니다. 커밋을 유지하려면 브랜치를 만드세요.</span>}
      <textarea rows={3} aria-label="커밋 메시지" aria-keyshortcuts="Control+Enter Meta+Enter" value={draft} disabled={writing}
        placeholder="커밋 메시지  ·  Ctrl + Enter" onChange={(e) => onDraft(e.target.value)}
        onKeyDown={(e) => {
            if (!(e.ctrlKey || e.metaKey) || e.key !== "Enter" || e.nativeEvent.isComposing || e.keyCode === 229) return;
            e.preventDefault();
            if (!e.repeat) commit();
          }} />
      <div className="gs-row">
        <label className="gs-grow"><input type="checkbox" checked={amend} disabled={!!state.operation || !state.head || busy}
          onChange={(e) => setAmend(e.target.checked)} /> 마지막 커밋 수정</label>
        <Button variant="primary" disabled={!allowed} icon={<Check size={15} />} onClick={commit}>
          {amend ? "커밋 수정" : "커밋"} · {staged}</Button>
      </div>
    </div>
  </div>;
}
