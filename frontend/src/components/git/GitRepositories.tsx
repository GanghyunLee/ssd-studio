import { useState, type Ref } from "react";
import { Boxes, Check, Ellipsis, GitBranch, GitMerge, Plus, Settings, Tag } from "lucide-react";
import type { DiffSelection, GitStatus } from "../../api/git";
import { Button, IconButton } from "../ui/Button";
import type { Run } from "./GitActions";

interface Props {
  state: GitStatus;
  ask: Run;
  select: (s: DiffSelection) => void;
  busy: boolean;
}

function matchingRefs(state: GitStatus, group: "heads" | "remotes" | "tags", filter: string) {
  const prefix = "refs/" + group + "/";
  const query = filter.trim().toLowerCase();
  return state.refs.filter((r) => r.name.startsWith(prefix))
    .map(({ name, oid }) => ({ name, oid, short: name.slice(prefix.length) }))
    .filter((r) => r.short.toLowerCase().includes(query));
}

export function Branches({ state, ask, select, busy, search }: Props & { search: Ref<HTMLInputElement> }) {
  const [filter, setFilter] = useState("");
  const [expanded, setExpanded] = useState("");
  const [settings, setSettings] = useState(false);
  const heads = matchingRefs(state, "heads", filter);
  const remotes = matchingRefs(state, "remotes", filter);
  return <section className="gs-list gs-branches" aria-label="브랜치">
    <div className="gs-bar">
      <GitBranch size={15} /><strong>브랜치</strong>
      <input type="search" ref={search} aria-label="브랜치 검색" placeholder="브랜치 검색" value={filter}
        onChange={(e) => setFilter(e.target.value)} />
      <IconButton size="sm" icon={<Settings size={15} />} label="원격 관리" aria-expanded={settings}
        onClick={() => setSettings(!settings)} />
    </div>
    <div className="gs-scroll" key={settings ? "settings" : "branches"}>
      {settings && <section>
        <div className="gs-section"><strong>원격 저장소</strong>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => ask("add-remote", "origin")}>원격 추가</Button></div>
        {state.remotes.map((name) => <div key={name} className="gs-module">
          <div className="gs-row"><strong className="gs-grow">{name}</strong>
            <Button size="sm" disabled={busy} onClick={() => ask("set-remote", name)}>URL 변경</Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => ask("remove-remote", name)}>제거</Button>
          </div>
          {state.remote_urls[name]?.map((url, i) => <code key={i}>{url}</code>)}
        </div>)}
      </section>}
      {(["heads", "remotes"] as const).map((group) => {
        const local = group === "heads";
        const refs = local ? heads : remotes;
        if (!refs.length) return null;
        return <section key={group}>
          <div className="gs-section"><strong>{local ? "로컬" : "원격"} · {refs.length}</strong></div>
          {refs.map(({ name, short, oid }) => {
            const current = local && short === state.branch;
            const open = !current && expanded === name;
            return <div key={name}>
              <div className="gs-file" data-active={current}>
                <button className="gs-pick" title={name + " · " + oid} onClick={() => select({ kind: "commit", oid })}>
                  {current && <Check size={14} />}<span className="gs-grow">{short}</span><code>{oid.slice(0, 7)}</code>
                </button>
                {current ? <b>현재</b> : <>
                  <Button size="sm" disabled={busy} aria-label={short + (local ? " 전환" : " 추적")}
                    onClick={() => local ? ask("switch", short) : ask("track", name)}>{local ? "전환" : "추적"}</Button>
                  <IconButton size="sm" label={short + " 작업"} icon={<Ellipsis size={15} />} aria-expanded={open}
                    onClick={() => setExpanded(open ? "" : name)} />
                </>}
              </div>
              {open && <div className="gs-row gs-branch-actions">
                <Button size="sm" icon={<GitMerge size={12} />} disabled={busy} onClick={() => ask("merge", name)}>병합</Button>
                <Button size="sm" disabled={busy || !state.branch || !!state.files.length || !!state.operation}
                  title="작업 폴더가 깨끗할 때 현재 브랜치를 선택한 참조 위로 이동" onClick={() => ask("rebase", name)}>리베이스</Button>
                {local && <Button size="sm" variant="ghost" disabled={busy} onClick={() => ask("delete-branch", short)}>삭제</Button>}
              </div>}
            </div>;
          })}
        </section>;
      })}
      {!heads.length && !remotes.length &&
        <div className="gs-empty">{filter ? "일치하는 브랜치가 없습니다." : "아직 브랜치가 없습니다."}</div>}
    </div>
  </section>;
}

export function Tags({ state, ask, select, busy }: Props) {
  const [filter, setFilter] = useState("");
  const tags = matchingRefs(state, "tags", filter);
  return <div className="gs-list">
    <div className="gs-bar">
      <input type="search" aria-label="태그 검색" placeholder="태그 검색" value={filter} onChange={(e) => setFilter(e.target.value)} />
      <Button size="sm" disabled={busy || !state.head} onClick={() => ask("tag")} icon={<Tag size={14} />}>태그 추가</Button>
    </div>
    <div className="gs-scroll">
      {tags.map(({ name, short, oid }) => <div className="gs-file" key={name}>
        <button className="gs-pick" title={name} onClick={() => select({ kind: "commit", oid })}>
          <span className="gs-grow">{short}</span><code>{oid.slice(0, 7)}</code>
        </button>
        <Button size="sm" icon={<GitMerge size={12} />} disabled={busy} onClick={() => ask("merge", name)}>병합</Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => ask("delete-tag", short)}>삭제</Button>
      </div>)}
      {!tags.length && <div className="gs-empty">{filter ? "일치하는 태그가 없습니다." : "태그가 없습니다."}</div>}
    </div>
  </div>;
}

export function Stashes({ state, ask, select, busy }: Props) {
  return <div className="gs-scroll">
    {state.stashes.map(({ oid, name }, i) => <div key={oid + i} className="gs-file">
      <button className="gs-pick" title={name} onClick={() => select({ kind: "stash", oid })}>
        <code>#{i}</code><span className="gs-grow">{name}</span>
      </button>
      <Button size="sm" disabled={busy} onClick={() => ask("apply", oid, String(i))}>적용</Button>
      <Button size="sm" disabled={busy} onClick={() => ask("pop", oid, String(i))}>Pop</Button>
      <Button size="sm" variant="ghost" disabled={busy} onClick={() => ask("drop", oid, String(i))}>삭제</Button>
    </div>)}
    {!state.stashes.length && <div className="gs-empty">보관한 변경이 없습니다.</div>}
  </div>;
}

export function Submodules({ state, ask, run, enter, busy, select }: Props & { run: Run; enter: (path: string) => void }) {
  const [changedOnly, setChangedOnly] = useState(false);
  const stagedPaths = new Set(state.files.filter((f) => f.staged).map((f) => f.path));
  const modules = state.modules.filter((m) => !changedOnly || m.dirty || m.head !== m.index || stagedPaths.has(m.path));
  const pointers = modules.filter((m) => m.head && m.head !== m.index).length;
  return <div className="gs-list">
    <div className="gs-bar">
      <label className="gs-grow"><input type="checkbox" checked={changedOnly} onChange={(e) => setChangedOnly(e.target.checked)} /> 변경만</label>
      <Button size="sm" disabled={busy || !state.modules.length} onClick={() => ask("sync")}>전체 동기화</Button>
      <Button size="sm" disabled={busy || !state.modules.length} onClick={() => ask("update")}>전체 초기화·갱신</Button>
      {!!pointers && <Button size="sm" disabled={busy} onClick={() => ask("stage-modules")}>모든 포인터 스테이징 · {pointers}</Button>}
      <IconButton size="sm" label="서브모듈 추가" icon={<Plus size={15} />} disabled={busy} onClick={() => ask("add-module")} />
    </div>
    <div className="gs-scroll">
      {!modules.length && <div className="gs-empty">{changedOnly ? "변경된 모듈이 없습니다." : "등록된 서브모듈이 없습니다."}</div>}
      {modules.map((m) => {
        const changed = !!m.head && m.head !== m.index;
        const staged = stagedPaths.has(m.path);
        return <section key={m.path} className="gs-module">
          <div className="gs-row">
            <button className="gs-pick" title={m.path} disabled={!m.head || busy} onClick={() => enter(m.path)}>
              <Boxes size={16} /><strong className="gs-grow">{m.path}</strong>
            </button>
            {m.dirty && <b className="gs-warn">내부 변경</b>}
            {changed && <b className="gs-warn">포인터 변경</b>}
            {staged && <b>스테이징됨</b>}
            <span>{m.error ? "오류" : !m.head ? "미초기화" : m.branch || "분리된 HEAD"}</span>
          </div>
          <div className="gs-row">
            <code title={m.index}>인덱스 {m.index.slice(0, 8)}</code>
            <code title={m.head}>→ HEAD {m.head.slice(0, 8) || "—"}</code>
            {m.error && <span className="gs-warn">{m.error}</span>}
          </div>
          <div className="gs-row">
            {m.head && <Button size="sm" disabled={busy} onClick={() => enter(m.path)}>열기</Button>}
            {staged && <Button size="sm" onClick={() => select({ kind: "staged", path: m.path })}>스테이징 비교</Button>}
            {changed && <>
              <Button size="sm" disabled={busy} onClick={() => select({ kind: "working", path: m.path })}>비교</Button>
              <Button size="sm" variant="primary" disabled={busy} onClick={() => run("stage", m.path)}>포인터 스테이징</Button>
            </>}
            <Button size="sm" disabled={busy || !!m.error} onClick={() => ask("update", m.path)}>{m.head ? "기록된 커밋으로" : "초기화"}</Button>
            <Button size="sm" disabled={busy || !!m.error} onClick={() => ask("update-remote", m.path)}>원격 최신으로</Button>
            <Button size="sm" variant="ghost" disabled={busy || !!m.error} onClick={() => ask("sync", m.path)}>URL 동기화</Button>
          </div>
        </section>;
      })}
    </div>
  </div>;
}
