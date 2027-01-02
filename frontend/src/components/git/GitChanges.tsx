import { Check, FileDiff, Minus, Plus, Undo2 } from "lucide-react";
import { useState, useSyncExternalStore } from "react";
import type { DiffSelection, GitStatus } from "../../api/git";
import { Button, IconButton } from "../ui/Button";
import type { Run } from "./GitActions";

// The session owns the drafts across repository switches. Only the form subscribes.
export function commitDrafts() {
  const drafts = new Map<string, string>();
  const listeners = new Set<() => void>();
  return {
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    get: (key: string) => drafts.get(key) ?? "",
    set(key: string, value: string) {
      if (value) drafts.set(key, value);
      else drafts.delete(key);
      for (const notify of listeners) notify();
    },
  };
}

export function indexChanges(state: GitStatus) {
  const working = state.files.filter((file) => file.working);
  const staged = state.files.filter((file) => file.staged);
  const stagedPaths = new Set(staged.map((file) => file.path));
  const modules = new Map(state.modules.map((m) => [m.path, m]));
  const changed = state.modules.filter((m) => m.dirty || m.index !== m.head || stagedPaths.has(m.path));
  return { working, staged, stagedPaths, modules, changed, conflict: state.files.some((file) => file.conflict) };
}

export type ChangeIndex = ReturnType<typeof indexChanges>;

interface Props {
  name: string;
  state: GitStatus;
  selection: DiffSelection | null;
  select: (selection: DiffSelection) => void;
  run: Run;
  ask: Run;
  enter: (path: string) => void;
  changes: ChangeIndex;
  drafts: ReturnType<typeof commitDrafts>;
  draftKey: string;
  busy: boolean;
  readBusy: boolean;
  writing: boolean;
}

export function GitChanges(props: Props) {
  const { name, state, selection, select, run, ask, enter, changes, busy } = props;
  const [filter, setFilter] = useState("");
  const query = filter.toLowerCase();
  const { conflict } = changes;
  return <div className="gs-changes">
    <div className="gs-bar"><FileDiff size={16} /><strong>변경 사항</strong>
      <span className="gs-grow" title={state.root}>{name} · {state.branch || "분리된 HEAD"}</span>
      <Button size="sm" disabled={busy || conflict || !state.files.length} onClick={() => ask("stash")}>Stash</Button>
    </div>
    {state.operation && state.operation !== "merge-recovery" && <div className="gs-bar gs-warn">
      <strong className="gs-grow">{state.operation === "sequencer" ? "체리픽·되돌리기" : state.operation} 진행 중</strong>
      {state.operation !== "sequencer" && <>
        <Button size="sm" disabled={busy} onClick={() => ask("abort")}>중단</Button>
        <Button size="sm" disabled={busy || conflict} onClick={() => ask("continue")}>계속</Button>
      </>}
    </div>}
    <input className="gs-filter" type="search" placeholder="파일 경로 검색" aria-label="변경 파일 경로 검색"
      value={filter} onChange={(e) => setFilter(e.target.value)} />
    <div className="gs-scroll">
      {(["working", "staged"] as const).map((kind) => {
        const work = kind === "working";
        const files = changes[kind];
        const visible = query ? files.filter((file) => file.path.toLowerCase().includes(query)) : files;
        return <section key={kind}>
          <div className="gs-section">
            <strong className="gs-grow">{work ? "작업 폴더" : "스테이징됨"} · {filter && visible.length + "/"}{files.length}</strong>
            <Button size="sm" variant="ghost" disabled={busy || conflict || !files.length || !!filter}
              title={filter ? "전체 적용 전 파일 필터를 지우세요." : undefined}
              onClick={() => run(work ? "stage-all" : "unstage-all")}>{work ? "모두 스테이징" : "모두 해제"}</Button>
          </div>
          {visible.length === 0 && <div className="gs-empty">{filter ? "검색과 일치하는 파일이 없습니다" : work ? "스테이징하지 않은 변경 사항이 없습니다" : "스테이징한 파일이 없습니다"}</div>}
          {visible.map((file) => {
            const module = changes.modules.get(file.path);
            const internalOnly = work && module?.dirty && module.index === module.head;
            const active = selection?.path === file.path && selection.kind === kind;
            return <div key={file.path} className="gs-file" data-active={active}>
              <button className="gs-pick" title={file.path} aria-pressed={active}
                onClick={() => select({ kind, path: file.path })}>
                <b data-code={file[kind]}>{file[kind]}</b><span className="gs-grow">{file.path}</span>
              </button>
              {module?.head && <Button size="sm" variant="ghost" onClick={() => enter(file.path)} disabled={props.readBusy}>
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
    <CommitForm {...props} />
  </div>;
}

function CommitForm({ drafts, draftKey, state, changes, busy, writing, ask, run }: Props) {
  const draft = useSyncExternalStore(drafts.subscribe, () => drafts.get(draftKey));
  const [amend, setAmend] = useState(false);
  const { conflict, staged } = changes;
  const allowed = !!draft.trim() && !conflict && !busy && (amend || staged.length > 0) && !state.operation;
  function commit() {
    if (allowed) (amend ? ask : run)(amend ? "amend" : "commit", "", draft);
  }
  return <div className="gs-compose">
    {conflict && state.operation !== "merge-recovery" &&
      <span className="gs-warn">충돌 파일을 해결한 뒤 + 버튼으로 스테이징하세요.</span>}
    {!state.branch && <span className="gs-warn">HEAD가 분리돼 있습니다. 커밋을 유지하려면 브랜치를 만드세요.</span>}
    <textarea rows={3} aria-label="커밋 메시지" aria-keyshortcuts="Control+Enter Meta+Enter" value={draft} disabled={writing}
      placeholder="커밋 메시지  ·  Ctrl + Enter" onChange={(e) => drafts.set(draftKey, e.target.value)}
      onKeyDown={(e) => {
        if (!(e.ctrlKey || e.metaKey) || e.key !== "Enter" || e.nativeEvent.isComposing || e.keyCode === 229) return;
        e.preventDefault();
        if (!e.repeat) commit();
      }} />
    <div className="gs-row">
      <label className="gs-grow"><input type="checkbox" checked={amend} disabled={!!state.operation || !state.head || busy}
        onChange={(e) => setAmend(e.target.checked)} /> 마지막 커밋 수정</label>
      <Button variant="primary" disabled={!allowed} icon={<Check size={15} />} onClick={commit}>
        {amend ? "커밋 수정" : "커밋"} · {staged.length}</Button>
    </div>
  </div>;
}
