import { Copy, ListTree, RefreshCw, Table2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useStudioDeps } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button, IconButton } from "../ui/Button";
import { InlineError } from "../ui/Feedback";
import { useNotify } from "../ui/Toasts";
import { DbRelations } from "./DbRelations";

interface DbSchemaPanelProps {
  sourceId: string;
  locked: boolean;
  onPreview: (table: string) => void;
}

export function DbSchemaPanel(props: DbSchemaPanelProps) {
  return <SchemaBrowser key={props.sourceId} {...props} />;
}

function SchemaBrowser({ sourceId, locked, onPreview }: DbSchemaPanelProps) {
  const { api } = useStudioDeps();
  const notify = useNotify();
  const [search, setSearch] = useState<string | null>(null);
  const [query, setQuery] = useState<string | null>(null);
  const [table, setTable] = useState("");

  // Drop old results immediately, even during the delay before the next search.
  useEffect(() => {
    if (search === null || query !== null || locked) return;
    const timer = window.setTimeout(() => setQuery(search), 250);
    return () => window.clearTimeout(timer);
  }, [search, query, locked]);

  const tables = useResource(query, (signal) => api.inspectDbSchema(sourceId, undefined, signal, query || undefined));
  const fields = useResource(table || null, (signal) => api.inspectDbSchema(sourceId, table, signal));
  const schema = tables.data;
  const columns = fields.data;
  const loading = search !== null && tables.status === "loading";

  function loadTables() {
    setTable("");
    if (search === null) {
      setSearch("");
      setQuery("");
    } else {
      setQuery(null);
    }
  }

  async function copyName(name: string) {
    try {
      await navigator.clipboard.writeText(name);
      notify.info("열 이름을 복사했습니다.");
    } catch {
      notify.error("열 이름을 복사하지 못했습니다. 클립보드 권한을 확인하세요.");
    }
  }

  return (
    <section className="ss-db__panel ss-db__schema" aria-label="스키마">
      <header className="ss-db__panel-header">
        <h3><ListTree size={16} aria-hidden /> 스키마</h3>
        <Button size="sm" variant="ghost" aria-label="스키마 새로 고침" busy={loading}
          disabled={locked} icon={<RefreshCw size={13} aria-hidden />} onClick={loadTables} />
      </header>
      <label className="ss-db__field">테이블 검색
        <input className="ss-input" type="search" maxLength={256} value={search ?? ""} disabled={locked}
          autoComplete="off" placeholder="이름 일부 입력" onChange={(event) => {
            setTable("");
            setSearch(event.target.value);
            setQuery(event.target.value ? null : "");
          }} />
      </label>
      {search === null && <Button size="sm" disabled={locked} onClick={loadTables}>
        테이블 불러오기
      </Button>}
      {loading && <p className="ss-db__hint" role="status">{search ? "테이블 검색 중…" : "테이블 불러오는 중…"}</p>}
      {tables.error != null && <InlineError error={tables.error} onRetry={locked ? undefined : tables.reload} />}
      {schema && (
        <>
          {schema.tables.length > 0 ? <label className="ss-db__field">테이블
            <select className="ss-select" value={table} disabled={locked} onChange={(event) => setTable(event.target.value)}>
              <option value="">테이블 선택</option>
              {schema.tables.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          </label> : <p className="ss-db__hint" role="status">
            {search ? "검색 결과가 없습니다." : "조회 가능한 테이블이 없습니다."}
          </p>}
          {schema.truncated && <p className="ss-db__hint" role="status">
            테이블 1,000개만 표시합니다. 검색어를 더 입력해 보세요.
          </p>}
        </>
      )}
      {table && <Button size="sm" icon={<Table2 size={14} aria-hidden />} disabled={locked}
        onClick={() => onPreview(table)}>50행 미리보기</Button>}
      {table && fields.status === "loading" && <p className="ss-db__hint" role="status">열 불러오는 중…</p>}
      {columns && (columns.columns.length > 0 ? <div className="ss-db__column-scroll">
        <table className="ss-db__columns" aria-label={`${table} 열`}>
          <thead><tr><th scope="col">열 이름</th><th scope="col">유형</th></tr></thead>
          <tbody>{columns.columns.map(({ name, type }) => <tr key={name}>
            <td><div className="ss-db__column-name">{name}
              <IconButton size="sm" label={`${name} 열 이름 복사`} icon={<Copy size={13} aria-hidden />}
                onClick={() => void copyName(name)} />
            </div></td>
            <td>{type}</td>
          </tr>)}</tbody>
        </table>
      </div> : <p className="ss-db__hint">표시할 열이 없습니다.</p>)}
      {columns?.truncated && <p className="ss-db__hint" role="status">열 일부만 표시합니다.</p>}
      {fields.error != null && <InlineError error={fields.error} onRetry={locked ? undefined : fields.reload} />}
      {table && <DbRelations key={table} sourceId={sourceId} table={table} locked={locked} />}
    </section>
  );
}
