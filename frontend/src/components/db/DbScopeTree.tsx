import { ChevronDown, ChevronRight } from "lucide-react";
import { memo, useCallback, useMemo, useEffect, useState, type ReactNode } from "react";
import type { DbSourceSettings, OracleSelection } from "../../api/studio";
import { useStudioDeps } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { DbTableButton } from "./DbTableButton";
import { Button } from "../ui/Button";
import { InlineError } from "../ui/Feedback";

interface Props {
  sourceId: string;
  locked: boolean;
  visible: boolean;
  onSave: (edit: DbSourceSettings) => Promise<void>;
  onOpen: (table: string) => void;
  selected?: string;
  columns: ReactNode;
}

type Picks = Map<string, Set<string> | null>;

const Page = memo(function CatalogPage({ sourceId, owner, schemaSearch, tableSearch, picks, setPick, applied, onOpen, selected, columns }: {
  applied: Picks | undefined;
  onOpen: Props["onOpen"];
  selected?: string;
  columns: ReactNode;
  sourceId: string;
  owner?: string;
  schemaSearch: string;
  tableSearch: string;
  picks: Picks;
  setPick: (owner: string, tables: Set<string> | null | undefined) => void;
}) {
  const { api } = useStudioDeps();
  const [offset, setOffset] = useState(0);
  const [expanded, setExpanded] = useState(new Set<string>());
  const { data, error, reload } = useResource(JSON.stringify([sourceId, owner, schemaSearch, tableSearch, offset]),
    (signal) => api.dbCatalog(sourceId, owner, owner ? "" : schemaSearch, tableSearch, offset, signal));
  if (error) return <InlineError error={error} onRetry={reload} />;
  if (!data) return <p role="status" className="ss-db__hint">{owner ? "테이블" : "스키마"} 불러오는 중…</p>;
  return <>
    {!data.names.length && <p role="status" className="ss-db__hint">일치하는 항목이 없습니다.</p>}
    {data.names.map((name) => {
      if (owner !== undefined) {
        const picked = picks.get(owner);
        const checked = picked === null || !!picked?.has(name);
        const allowed = applied?.get(owner);
        const fullName = owner + "." + name;
        const table = applied ? fullName : name;
        const canOpen = applied ? allowed === null || allowed?.has(name) : data.own_schema;
        const open = canOpen && selected === table;
        return <div key={name}>
          <div className="ss-db-scope__row">
            <input type="checkbox" checked={checked} disabled={picked === null} aria-label={fullName}
              onChange={() => {
                const next = new Set(picked);
                if (checked) next.delete(name); else next.add(name);
                setPick(owner, next);
              }} />
            {canOpen ? <DbTableButton name={name} table={table} open={!!open} onOpen={onOpen} />
              : <span className="ss-db__hint" title="범위 적용 후 상세를 볼 수 있습니다.">{name}</span>}
          </div>
          {canOpen && open && columns}
        </div>;
      }
      const open = expanded.has(name);
      const tables = picks.get(name);
      return <div key={name}>
        <div className="ss-db-scope__row">
          <Button size="sm" variant="ghost" aria-label={name + (open ? " 접기" : " 펼치기")}
            aria-expanded={open} icon={open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            onClick={() => {
              const next = new Set(expanded);
              if (open) next.delete(name); else next.add(name);
              setExpanded(next);
            }} />
          <label className="ss-db-scope__row">
            <input type="checkbox" checked={tables === null} aria-label={name + " 전체"}
              ref={(node) => { if (node) node.indeterminate = !!tables?.size; }}
              onChange={(event) => setPick(name, event.target.checked ? null : undefined)} />
            <strong>{name}</strong>
          </label>
          <span className="ss-db__hint">{tables === null ? "전체 선택" : tables ? tables.size + "개 선택" : ""}</span>
        </div>
        {open && <div className="ss-db-scope__children">
          {tables === null && <span className="ss-db__hint">개별 선택하려면 스키마 체크를 해제하세요.</span>}
          <Page sourceId={sourceId} owner={name} schemaSearch="" tableSearch={tableSearch} picks={picks} setPick={setPick}
            applied={applied} onOpen={onOpen} selected={selected} columns={columns} />
        </div>}
      </div>;
    })}
    {(offset > 0 || data.truncated) && <div className="ss-db-scope__row">
      <Button size="sm" disabled={!offset} onClick={() => setOffset(offset - 100)}>이전</Button>
      <span>{offset / 100 + 1}쪽</span>
      <Button size="sm" disabled={!data.truncated} onClick={() => setOffset(offset + 100)}>다음</Button>
    </div>}
  </>;
});

export function DbScopeTree(props: Props) {
  const { api } = useStudioDeps();
  const [opened, setOpened] = useState(props.visible);
  if (props.visible && !opened) setOpened(true);
  const { data, error, reload } = useResource(opened ? props.sourceId : null, (signal) => api.getDbSourceSettings(props.sourceId, signal));
  if (error) return <InlineError error={error} onRetry={reload} />;
  if (!data) return <p role="status">접속 정보 불러오는 중…</p>;
  return <ScopeEditor {...props} settings={data} />;
}

function ScopeEditor({ sourceId, locked, visible, onSave, settings, onOpen, selected, columns }: Props & { settings: DbSourceSettings }) {
  const [applied] = useState<Picks>(() => new Map(settings.oracle_scope?.map(({ owner, tables }) => [owner, tables && new Set(tables)])));
  const [picks, setPicks] = useState(applied);
  const [schemaSearch, setSchemaSearch] = useState("");
  const [tableSearch, setTableSearch] = useState("");
  const searchKey = JSON.stringify([schemaSearch, tableSearch]);
  const [ready, setReady] = useState(visible && !locked ? searchKey : null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [useDefault, setUseDefault] = useState(false);
  const [onlyPicked, setOnlyPicked] = useState(false);
  useEffect(() => {
    if (!visible || locked || searchKey === ready) return;
    const timer = setTimeout(() => setReady(searchKey), 300);
    return () => clearTimeout(timer);
  }, [searchKey, ready, visible, locked]);

  const selection = useMemo(() => Array.from(picks, ([owner, tables]): OracleSelection =>
    ({ owner, tables: tables && [...tables] })), [picks]);
  const whole = selection.filter(({ tables }) => tables === null).length;
  const count = selection.reduce((sum, { tables }) => sum + (tables?.length ?? 0), 0);
  const tooMany = picks.size > 128 || count > 1000;
  const setPick = useCallback((owner: string, tables: Set<string> | null | undefined) => {
    setPicks(current => {
      const next = new Map(current);
      if (tables === undefined || tables?.size === 0) next.delete(owner); else next.set(owner, tables);
      return next;
    });
    setError(null);
  }, []);
  async function save() {
    if (saving || locked) return;
    setSaving(true);
    setError(null);
    try {
      const edit = { ...settings };
      if (useDefault) delete edit.oracle_scope;
      else edit.oracle_scope = selection;
      await onSave(edit);
    } catch (failure) {
      setError(failure);
    } finally {
      setSaving(false);
    }
  }
  const dirty = useDefault ? settings.oracle_scope !== undefined : picks.size !== applied.size ||
    (settings.oracle_scope === undefined && picks !== applied) || selection.some(({ owner, tables }) => {
      const old = applied.get(owner);
      return tables === null ? old !== null : !old || tables.length !== old.size || tables.some((name) => !old.has(name));
    });

  return <div className="ss-db-scope">
    <fieldset className="ss-db-source-form" disabled={locked || saving || useDefault}>
      <label>스키마 검색<input className="ss-input" type="search" disabled={onlyPicked} maxLength={128} value={schemaSearch}
        onChange={(event) => setSchemaSearch(event.target.value)} /></label>
      <label>테이블 검색<input className="ss-input" type="search" disabled={onlyPicked} maxLength={128} value={tableSearch}
        onChange={(event) => setTableSearch(event.target.value)} /></label>
      <div className="ss-db-source-form__full ss-db__hint">스키마 전체 선택은 검색 밖의 테이블과 앞으로 추가될 테이블도 포함합니다.</div>
      <div className="ss-db-source-form__full ss-db-scope__list">
        {onlyPicked ? <>
          {!selection.length && <p className="ss-db__hint">선택한 항목이 없습니다.</p>}
          {selection.map(({ owner, tables }) => <div key={owner}>
            {tables === null ? <label className="ss-db-scope__row">
              <input type="checkbox" checked onChange={() => setPick(owner, undefined)} />{owner} 전체
            </label> : tables.map((name) => <label key={name} className="ss-db-scope__row">
              <input type="checkbox" checked onChange={() => setPick(owner, new Set(tables.filter((table) => table !== name)))} />
              {owner}.{name}
            </label>)}
          </div>)}
        </> : ready === searchKey
          ? <Page key={searchKey} sourceId={sourceId} schemaSearch={schemaSearch} tableSearch={tableSearch}
            picks={picks} setPick={setPick}
            applied={settings.oracle_scope ? applied : undefined} onOpen={onOpen} selected={selected} columns={columns} />
          : <p role="status">검색 중…</p>}
      </div>
      <div className="ss-db-source-form__full ss-db-scope__row">
        <strong>스키마 전체 {whole}개 · 개별 테이블 {count}개</strong>
        <Button size="sm" variant="ghost" onClick={() => setOnlyPicked(!onlyPicked)}>
          {onlyPicked ? "목록으로" : "선택만 보기"}
        </Button>
        <Button size="sm" variant="ghost" disabled={!picks.size && settings.oracle_scope !== undefined} onClick={() => setPicks(new Map())}>선택 해제</Button>
      </div>
      {tooMany && <span role="alert" className="ss-db-source-form__full ss-db__warning">스키마 최대 128개, 개별 테이블 최대 1,000개까지 선택하세요.</span>}
    </fieldset>
    {settings.oracle_scope !== undefined && <label className="ss-db-scope__row">
      <input type="checkbox" checked={useDefault} disabled={saving || locked}
        onChange={(event) => setUseDefault(event.target.checked)} />기본 범위로 복원</label>}
    {dirty && <>
      {!picks.size && !useDefault && <p className="ss-db__warning">선택 없이 적용하면 조회할 테이블이 없습니다.</p>}
      <p className="ss-db__warning">적용하면 SQL 탭, 초안과 결과가 초기화됩니다.</p>
      <div className="ss-db__toolbar-actions">
        <Button size="sm" variant="ghost" disabled={locked || saving} onClick={() => {
          setPicks(applied); setUseDefault(false); setError(null);
        }}>변경 취소</Button>
        <Button size="sm" variant="primary" busy={saving} disabled={locked || (!useDefault && tooMany)}
          onClick={() => void save()}>범위 적용</Button>
      </div>
    </>}
    {error != null && <InlineError error={error} />}
  </div>;
}
