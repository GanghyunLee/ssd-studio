import { ListTree, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { DbSchema } from "../../api/studio";
import { useStudioDeps } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { InlineError } from "../ui/Feedback";
import { DbRelations } from "./DbRelations";

export function DbSchemaPanel({ sourceId, locked }: { sourceId: string; locked: boolean }) {
  const { api } = useStudioDeps();
  const [schema, setSchema] = useState<DbSchema | null>(null);
  const [table, setTable] = useState("");
  const [columns, setColumns] = useState<DbSchema | null>(null);
  const [loading, setLoading] = useState<"tables" | "columns" | null>(null);
  const [error, setError] = useState<unknown>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function inspect(target?: string) {
    if (locked) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(target ? "columns" : "tables");
    setError(null);
    setColumns(null);
    setTable(target ?? "");
    if (!target) setSchema(null);
    try {
      const response = await api.inspectDbSchema(sourceId, target, controller.signal);
      if (controller.signal.aborted) return;
      if (target) setColumns(response);
      else setSchema(response);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure);
    } finally {
      if (!controller.signal.aborted) setLoading(null);
    }
  }

  return (
    <section className="ss-db__panel ss-db__schema" aria-label="스키마">
      <header className="ss-db__panel-header">
        <h3><ListTree size={16} aria-hidden /> 스키마</h3>
        <Button size="sm" variant="ghost" aria-label="스키마 새로 고침" busy={loading === "tables"}
          disabled={locked} icon={<RefreshCw size={13} aria-hidden />} onClick={() => void inspect()} />
      </header>
      {!schema && !loading && error === null && <Button size="sm" disabled={locked} onClick={() => void inspect()}>
        테이블 불러오기
      </Button>}
      {schema && (
        <>
          {schema.tables.length > 0 ? <label className="ss-db__field">테이블
            <select className="ss-select" value={table} disabled={locked} onChange={(event) => {
              const next = event.target.value;
              if (next) void inspect(next);
              else {
                request.current?.abort();
                setLoading(null);
                setColumns(null);
                setTable("");
                setError(null);
              }
            }}>
              <option value="">테이블 선택</option>
              {schema.tables.map((name) => <option key={name}>{name}</option>)}
            </select>
          </label> : <p className="ss-db__hint">조회 가능한 테이블이 없습니다.</p>}
          {schema.truncated && <p className="ss-db__hint" role="status">테이블 일부만 표시합니다.</p>}
        </>
      )}
      {loading && <p className="ss-db__hint" role="status">{loading === "tables" ? "테이블" : "열"} 불러오는 중…</p>}
      {columns && (columns.columns.length > 0 ? <div className="ss-db__column-scroll">
        <table className="ss-db__columns" aria-label={`${table} 열`}>
          <thead><tr><th scope="col">열 이름</th><th scope="col">유형</th></tr></thead>
          <tbody>{columns.columns.map(({ name, type }) => <tr key={name}><td>{name}</td><td>{type}</td></tr>)}</tbody>
        </table>
      </div> : <p className="ss-db__hint">표시할 열이 없습니다.</p>)}
      {columns?.truncated && <p className="ss-db__hint" role="status">열 일부만 표시합니다.</p>}
      {table && <DbRelations sourceId={sourceId} table={table} locked={locked} />}
      {error !== null && <InlineError error={error} onRetry={locked ? undefined : () => void inspect(table || undefined)} />}
    </section>
  );
}
