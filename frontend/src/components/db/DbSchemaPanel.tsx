import { ChevronDown, ChevronRight, ListTree, RefreshCw, Table2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useStudioDeps } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { InlineError } from "../ui/Feedback";
import type { DbSourceSettings } from "../../api/studio";
import type { ColumnCandidates } from "../agent/AgentChat";
import { DbScopeTree } from "./DbScopeTree";
import { DbTableDetails } from "./DbTableDetails";
import type { ExportTable } from "./DbExport";

interface DbSchemaPanelProps {
  sourceId: string;
  visible?: boolean;
  locked: boolean;
  onPreview: (table: string) => void;
  onExport?: (table: ExportTable) => void;
  onScope?: (settings: DbSourceSettings) => Promise<void>;
  scopeLocked?: boolean;
  candidates?: ColumnCandidates;
  onNames?: (tables: string[], columns: string[]) => void;
  scoped?: boolean;
}

export function DbSchemaPanel(props: DbSchemaPanelProps) {
  return <SchemaBrowser key={props.sourceId} {...props} />;
}

function SchemaBrowser({ sourceId, visible = true, locked, onPreview, onExport, onScope, scoped, scopeLocked, candidates, onNames }: DbSchemaPanelProps) {
  const { api } = useStudioDeps();
  const [catalog, setCatalog] = useState(!!onScope);
  const [mode, setMode] = useState<"table" | "column">("table");
  const [search, setSearch] = useState<string | null>(null);
  const [query, setQuery] = useState<string | null>(null);
  const [selection, setSelection] = useState<{ table: string; column?: string } | null>(null);
  const fields = useResource(selection?.table ?? null,
    (signal) => api.inspectDbSchema(sourceId, selection!.table, signal));
  const columns = selection && fields.data && <div className="ss-db-scope__children" role="group"
    aria-label={selection.table + " 열 이름"}>
    {fields.data.columns.map(({ name }) =>
      <button className="ss-db__tree-entry" key={name} disabled={locked} aria-current={selection.column === name || undefined}
        onClick={() => setSelection({ table: selection.table, column: name })}>{name}</button>)}
  </div>;
  const byTable = mode === "table";
  const canSearch = byTable ? search !== null : Boolean(search?.trim());
  const searchLabel = byTable ? "테이블 검색" : "열 검색";

  // Drop old results immediately, even during the delay before the next search.
  useEffect(() => {
    if (!visible || catalog || search === null || !canSearch || query !== null || locked) return;
    const timer = window.setTimeout(() => setQuery(search), 250);
    return () => window.clearTimeout(timer);
  }, [search, query, locked, canSearch, mode, catalog, visible]);

  const tables = useResource(!catalog && byTable ? query : null,
    (signal) => api.inspectDbSchema(sourceId, undefined, signal, query || undefined));
  const matches = useResource(catalog || byTable ? null : query, (signal) => api.searchDbColumns(sourceId, query ?? "", signal));
  useEffect(() => {
    if (tables.data) onNames?.(tables.data.tables, []);
    if (matches.data) onNames?.(matches.data.columns.map((item) => item.table), matches.data.columns.map((item) => item.column));
    if (selection && fields.data) onNames?.([selection.table], fields.data.columns.map((item) => item.name));
  }, [tables.data, matches.data, selection, fields.data, onNames]);

  const results = byTable ? tables : matches;
  const loading = canSearch && (query === null || results.status === "loading");

  function toggleTable(table: string) {
    setSelection(selection?.table === table ? null : { table });
  }

  function refreshSearch() {
    setSelection(null);
    if (search === null) {
      setSearch("");
      setQuery("");
    } else {
      setQuery(null);
    }
  }

  return (
    <section className="ss-db__panel ss-db__schema" aria-label="스키마">
      <header className="ss-db__panel-header">
        <h3><ListTree size={16} aria-hidden /> 스키마</h3>
        {!catalog && <Button size="sm" variant="ghost" aria-label="스키마 새로 고침" busy={loading}
          disabled={locked || (!byTable && !canSearch)} icon={<RefreshCw size={13} aria-hidden />} onClick={refreshSearch} />}
      </header>
      {candidates && <details className="ss-db__candidates">
        <summary>에이전트 열 후보 · 최근 {candidates.column_names.length}개{candidates.truncated && " (일부)"}</summary>
        <div className="ss-db__tree">
          {candidates.column_names.map(({ table, column }) =>
            <button className="ss-db__tree-entry" key={JSON.stringify([table, column])}
              disabled={locked} aria-current={(selection?.table === table && selection.column === column) || undefined}
              onClick={() => setSelection({ table, column })}>{table} · {column}</button>)}
        </div>
      </details>}
      {onScope && <>
        <div className="ss-db__toolbar-actions">
          <Button size="sm" disabled={locked} aria-pressed={catalog} variant={catalog ? "primary" : "ghost"}
            onClick={() => { setCatalog(true); setSelection(null); }}>범위 선택</Button>
          <Button size="sm" disabled={locked} aria-pressed={!catalog} variant={catalog ? "ghost" : "primary"}
            onClick={() => {
              setCatalog(false);
              setSelection(null);
              if (mode === "table" && search === null) refreshSearch();
            }}>현재 범위 검색</Button>
        </div>
        <span className="ss-db__hint">{scoped ? "적용 중 · 선택 범위 (스키마.테이블)" : "적용 중 · 로그인 계정 소유 테이블"}</span>
        <div hidden={!catalog}>
          <DbScopeTree sourceId={sourceId} visible={visible && catalog} locked={locked || !!scopeLocked} onSave={onScope}
            onOpen={toggleTable} selected={selection?.table} columns={catalog && columns} />
        </div>
      </>}
      {!catalog && <>
        <label className="ss-db__field">검색 대상
          <select className="ss-select" value={mode} disabled={locked} onChange={(event) => {
            const next = event.target.value === "table" ? "table" : "column";
            setMode(next);
            setSelection(null);
            setQuery(next === "table" && search === "" ? "" : null);
          }}>
            <option value="table">테이블 이름</option>
            <option value="column">열 이름</option>
          </select>
        </label>
        <label className="ss-db__field">{searchLabel}
          <input className="ss-input" type="search" maxLength={256} value={search ?? ""} disabled={locked}
            autoComplete="off" placeholder="이름 일부 입력" onChange={(event) => {
              const value = event.target.value;
              setSelection(null);
              setSearch(value);
              setQuery(byTable && !value ? "" : null);
            }} />
        </label>
        {byTable && search === null && <Button size="sm" disabled={locked} onClick={refreshSearch}>
          테이블 불러오기
        </Button>}
        {!byTable && !canSearch && <p className="ss-db__hint">열 이름의 일부를 입력하세요.</p>}
        {loading && <p className="ss-db__hint" role="status">{search ? `${searchLabel} 중…` : "테이블 불러오는 중…"}</p>}
        {results.error != null && <InlineError error={results.error} onRetry={locked ? undefined : refreshSearch} />}
        {tables.data && (
          <>
            {tables.data.tables.length > 0 ? <div className="ss-db__tree" role="group" aria-label="테이블">
              {tables.data.tables.map((name) => {
                const open = selection?.table === name;
                return <div key={name}>
                  <button className="ss-db__tree-entry" disabled={locked} aria-expanded={open}
                    onClick={() => toggleTable(name)}>
                    {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                    <Table2 size={14} />{name}
                  </button>
                  {open && columns}
                </div>;
              })}
            </div> : <p className="ss-db__hint" role="status">
              {search ? "검색 결과가 없습니다." : "조회 가능한 테이블이 없습니다."}
            </p>}
            {tables.data.truncated && <p className="ss-db__hint" role="status">
              테이블 1,000개만 표시합니다. 검색어를 더 입력해 보세요.
            </p>}
          </>
        )}
        {matches.data && <>
          {matches.data.columns.length > 0 ? <ul className="ss-db__column-matches" aria-label="열 검색 결과">
            {matches.data.columns.map(({ table, column, type, comment }) => (
              <li key={JSON.stringify([table, column])}>
                <Button size="sm" variant="ghost" className="ss-db__column-match" disabled={locked}
                  aria-label={`${table} · ${column}`} aria-current={(selection?.table === table && selection.column === column) || undefined}
                  onClick={() => setSelection({ table, column })}>
                  <span className="ss-db__hint">{table}</span>
                  <strong>{column}</strong>
                  <span className="ss-db__hint">{type}</span>
                  {comment && <span className="ss-db__hint ss-db__comment">{comment}</span>}
                </Button>
              </li>
            ))}
          </ul> : <p className="ss-db__hint" role="status">검색 결과가 없습니다.</p>}
          {matches.data.truncated && <p className="ss-db__warning" role="status">
            열 검색 결과의 일부가 생략되었거나 설명이 잘렸습니다.
          </p>}
        </>}
      </>}
      {selection && <DbTableDetails key={selection.table} fields={fields} sourceId={sourceId} locked={locked}
        table={selection.table} column={selection.column} onPreview={onPreview} onExport={onExport} />}
    </section>
  );
}
