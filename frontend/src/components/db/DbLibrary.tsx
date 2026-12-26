import { History, Pencil, Plus, Star, Trash2 } from "lucide-react";
import { useId, useState } from "react";
import type { DbFavorite } from "../../api/studio";
import { useStudioDeps } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button, IconButton } from "../ui/Button";
import { ConfirmDialog, Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import "./DbLibrary.css";

export interface DbHistoryItem {
  sql: string;
  at: number;
  success: boolean;
  rows?: number;
}

interface LibraryProps {
  sourceId: string;
  active: boolean;
  locked: boolean;
  sql: string;
  history: DbHistoryItem[];
  onClearHistory: () => void;
  onOpen: (sql: string) => void;
}

type LibraryView = "history" | "favorites";

export function DbLibrary(props: LibraryProps) {
  const [view, setView] = useState<LibraryView | null>(null);
  return <>
    <Button size="sm" icon={<History size={14} aria-hidden />} disabled={props.locked}
      onClick={() => setView("history")}>SQL 이력</Button>
    <Button size="sm" icon={<Star size={14} aria-hidden />} disabled={props.locked}
      onClick={() => setView("favorites")}>즐겨찾기</Button>
    {props.active && view && <LibraryDialog key={props.sourceId} {...props} view={view} close={() => setView(null)} />}
  </>;
}

function LibraryDialog({ view, sourceId, sql, locked, history, onOpen, onClearHistory, close }: LibraryProps & {
  view: LibraryView;
  close: () => void;
}) {
  const { api } = useStudioDeps();
  const [query, setQuery] = useState("");
  const [folder, setFolder] = useState("");
  const [editing, setEditing] = useState<DbFavorite | null>(null);
  const [removing, setRemoving] = useState<DbFavorite | null>(null);
  const [clearing, setClearing] = useState(false);
  const isHistory = view === "history";
  // Discard the old list after a write, even when the following read fails.
  const [revision, setRevision] = useState(0);
  const favorites = useResource(isHistory ? null : `${sourceId}:${revision}`, (signal) => api.listDbFavorites(sourceId, signal));
  const items = favorites.data ?? [];
  const folders = [...new Set(items.map((item) => item.folder).filter(Boolean))].sort();
  const term = query.trim().toLowerCase();
  const matches = (value: string) => value.toLowerCase().includes(term);
  const recent = history.filter((item) => matches(item.sql));
  const saved = items.filter((item) => (!folder || item.folder === folder)
    && [item.name, item.folder, item.sql].some(matches))
    .sort((a, b) => a.folder.localeCompare(b.folder) || a.name.localeCompare(b.name));

  function open(text: string) {
    if (locked) return;
    onOpen(text);
    close();
  }

  if (clearing) return <ConfirmDialog title="SQL 이력 지우기" tone="danger" confirmLabel="전체 지우기"
    message="이 소스의 모든 실행 이력을 지울까요?" onClose={() => setClearing(false)}
    onConfirm={() => { onClearHistory(); close(); }} />;
  if (removing) return <ConfirmDialog title="즐겨찾기 삭제" tone="danger" confirmLabel="삭제"
    message={<>‘{removing.name}’ 즐겨찾기를 삭제할까요?</>} onClose={() => setRemoving(null)}
    onConfirm={async () => {
      await api.deleteDbFavorite(sourceId, removing.id);
      setFolder("");
      setRevision((value) => value + 1);
    }} />;
  if (editing) return <FavoriteEditor sourceId={sourceId} initial={editing} folders={folders}
    onClose={() => setEditing(null)} onSaved={() => {
      setEditing(null);
      setFolder("");
      setQuery("");
      setRevision((value) => value + 1);
    }} />;

  return <Dialog title={isHistory ? "SQL 이력" : "즐겨찾기"} size="lg" onClose={close}
    description={isHistory ? "이 소스에서 실행한 최근 100건을 이번 화면 세션에만 보관합니다."
      : "SQL을 새 탭에 열고 실행 전에 다시 검토합니다."}>
    <div className="ss-db-library__tools">
      <input type="search" className="ss-input" aria-label="SQL 검색" value={query}
        placeholder={isHistory ? "SQL 검색" : "이름, 폴더, SQL 검색"} onChange={(e) => setQuery(e.target.value)} />
      {isHistory
        ? <Button disabled={!history.length} onClick={() => setClearing(true)}>이력 지우기</Button>
        : <>
          <select className="ss-select" aria-label="폴더 선택" value={folder} onChange={(e) => setFolder(e.target.value)}>
            <option value="">모든 폴더</option>
            {folders.map((name) => <option key={name} value={name}>{name}</option>)}
          </select>
          <Button icon={<Plus size={14} aria-hidden />} disabled={locked || !sql.trim()}
            onClick={() => setEditing({ id: "", name: "", folder, sql })}>현재 SQL 추가</Button>
        </>}
    </div>
    {!isHistory && favorites.error !== null && <InlineError error={favorites.error} onRetry={favorites.reload} />}
    {!isHistory && favorites.status === "loading" && <p role="status">즐겨찾기 불러오는 중…</p>}
    {(isHistory ? !recent.length : favorites.status === "ready" && !saved.length) &&
      <p className="ss-db__hint">{term || folder ? "검색 결과가 없습니다."
        : isHistory ? "아직 실행 이력이 없습니다." : "저장한 즐겨찾기가 없습니다. 편집기에 SQL을 입력한 뒤 추가하세요."}</p>}
    <ul className="ss-db-library__list">
      {isHistory ? recent.map((item, i) => <li key={i}>
        <div className="ss-db-library__tools">
          <span className="ss-db__hint">{new Date(item.at).toLocaleString("ko-KR")}</span>
          <span className={item.success ? "ss-db__hint" : "ss-db__warning"}>
            {item.success ? `성공 · ${item.rows ?? 0}행` : "실패"}
          </span>
          <Button size="sm" disabled={locked} onClick={() => open(item.sql)}>새 탭에서 열기</Button>
        </div>
        <pre className="ss-db__confirmation-sql">{item.sql}</pre>
      </li>) : saved.map((item) => <li key={item.id}>
        <div className="ss-db-library__tools">
          <strong>{item.folder && <span className="ss-db__hint">{item.folder} / </span>}{item.name}</strong>
          <IconButton label={`${item.name} 편집`} icon={<Pencil size={14} aria-hidden />} onClick={() => setEditing(item)} />
          <IconButton label={`${item.name} 삭제`} icon={<Trash2 size={14} aria-hidden />} onClick={() => setRemoving(item)} />
          <Button size="sm" disabled={locked} onClick={() => open(item.sql)}>새 탭에서 열기</Button>
        </div>
        <pre className="ss-db__confirmation-sql">{item.sql}</pre>
      </li>)}
    </ul>
  </Dialog>;
}

function FavoriteEditor({ sourceId, initial, folders, onClose, onSaved }: {
  sourceId: string;
  initial: DbFavorite;
  folders: string[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const { api } = useStudioDeps();
  const list = useId();
  const [name, setName] = useState(initial.name);
  const [folder, setFolder] = useState(initial.folder);
  const [sql, setSql] = useState(initial.sql);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    setError(null);
    const input = { name: name.trim(), folder: folder.trim(), sql };
    try {
      if (initial.id) await api.editDbFavorite(sourceId, initial.id, input);
      else await api.addDbFavorite(sourceId, input);
      onSaved();
    } catch (failure) {
      setError(failure);
      setBusy(false);
    }
  }

  return <Dialog title={initial.id ? "즐겨찾기 편집" : "즐겨찾기 추가"} size="lg" closeDisabled={busy} onClose={onClose}
    footer={<>
      <Button variant="ghost" disabled={busy} onClick={onClose}>취소</Button>
      <Button variant="primary" disabled={!name.trim() || !sql.trim()} busy={busy} onClick={() => void save()}>저장</Button>
    </>}>
    <label className="ss-db__field">이름
      <input className="ss-input" maxLength={128} value={name} disabled={busy} onChange={(e) => setName(e.target.value)} />
    </label>
    <label className="ss-db__field">폴더
      <input className="ss-input" list={list} maxLength={128} value={folder} disabled={busy}
        placeholder="선택하거나 새 폴더 이름 입력 (선택 사항)" onChange={(e) => setFolder(e.target.value)} />
    </label>
    <datalist id={list}>{folders.map((value) => <option key={value} value={value} />)}</datalist>
    <label className="ss-db__field">저장할 SQL
      <textarea className="ss-textarea ss-db-library__sql" value={sql} rows={7} maxLength={16000}
        spellCheck={false} disabled={busy} onChange={(e) => setSql(e.target.value)} />
    </label>
    <p className="ss-db__warning">SQL 원문을 studio.json에 평문으로 저장합니다. 민감한 값은 :name 같은 파라미터로 바꾸세요.</p>
    {error !== null && <InlineError error={error} />}
  </Dialog>;
}
