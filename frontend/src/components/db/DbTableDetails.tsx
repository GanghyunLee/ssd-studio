import { Copy, Download, Table2 } from "lucide-react";
import { useEffect, useRef } from "react";
import { useStudioDeps } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button, IconButton } from "../ui/Button";
import { InlineError } from "../ui/Feedback";
import { useNotify } from "../ui/Toasts";
import { DbIndexes } from "./DbIndexes";
import type { ExportTable } from "./DbExport";
import { DbRelations } from "./DbRelations";

interface Props {
  sourceId: string;
  table: string;
  column?: string;
  locked: boolean;
  onPreview: (table: string) => void;
  onExport?: (table: ExportTable) => void;
}

export function DbTableDetails({ sourceId, table, column, locked, onPreview, onExport }: Props) {
  const { api } = useStudioDeps();
  const notify = useNotify();
  const fields = useResource(table, (signal) => api.inspectDbSchema(sourceId, table, signal));
  const schema = fields.data;
  const match = useRef<HTMLTableCellElement>(null);

  useEffect(() => {
    match.current?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [schema, column]);

  async function copyName(name: string) {
    try {
      await navigator.clipboard.writeText(name);
      notify.info("열 이름을 복사했습니다.");
    } catch {
      notify.error("열 이름을 복사하지 못했습니다. 클립보드 권한을 확인하세요.");
    }
  }

  return (
    <>
      <h4 className="ss-db__table-name">{table}</h4>
      {schema?.table_comment && <dl className="ss-db__table-comment">
        <dt>테이블 설명</dt>
        <dd className="ss-db__comment">{schema.table_comment}</dd>
      </dl>}
      <div className="ss-db__toolbar-actions">
        <Button size="sm" icon={<Table2 size={14} aria-hidden />} disabled={locked}
          onClick={() => onPreview(table)}>50행 미리보기</Button>
        {onExport && <Button size="sm" icon={<Download size={14} aria-hidden />} disabled={locked || !schema}
          onClick={() => schema && onExport({ name: table, columns: schema.columns })}>테이블 내보내기</Button>}
      </div>
      {fields.status === "loading" && <p className="ss-db__hint" role="status">열 불러오는 중…</p>}
      {column && schema && !schema.columns.some(({ name }) => name === column) &&
        <p className="ss-db__hint ss-db__comment" role="status">{column} 열이 현재 상세 목록에 없습니다.</p>}
      {schema && (schema.columns.length > 0 ? <div className="ss-db__column-scroll" role="region"
        tabIndex={0} aria-label="열 목록">
        <table className="ss-db__columns" role="table" aria-label={`${table} 열`}>
          <thead role="rowgroup"><tr role="row">
            <th scope="col" role="columnheader">열 이름</th><th scope="col" role="columnheader">유형</th>
            <th scope="col" role="columnheader">NULL 허용</th><th scope="col" role="columnheader">설명</th>
          </tr></thead>
          <tbody role="rowgroup">{schema.columns.map(({ name, type, nullable, comment }) => <tr key={name}
            role="row" aria-current={name === column || undefined}>
            <td role="cell" className="ss-db__column-identity" ref={name === column ? match : undefined}>
              <div className="ss-db__column-name"><span>{name}</span>
                <IconButton size="sm" label={`${name} 열 이름 복사`} icon={<Copy size={13} aria-hidden />}
                  onClick={() => void copyName(name)} />
              </div>
            </td>
            <td role="cell"><span className="ss-db__column-label" aria-hidden>유형</span>{type}</td>
            <td role="cell"><span className="ss-db__column-label" aria-hidden>NULL 허용</span>
              {nullable == null ? "미확인" : nullable ? "허용" : "허용 안 함"}
            </td>
            <td role="cell" className="ss-db__column-comment"><span className="ss-db__column-label" aria-hidden>설명</span>
              <span className="ss-db__comment">{comment ?? "—"}</span>
            </td>
          </tr>)}</tbody>
        </table>
      </div> : !schema.truncated && <p className="ss-db__hint" role="status">표시할 열이 없습니다.</p>)}
      {schema?.truncated && <p className="ss-db__warning" role="status">
        열 또는 설명의 일부가 생략되었거나 설명이 잘렸습니다.
      </p>}
      {fields.error != null && <InlineError error={fields.error} onRetry={locked ? undefined : fields.reload} />}
      <DbRelations sourceId={sourceId} table={table} locked={locked} />
      <DbIndexes sourceId={sourceId} table={table} locked={locked} />
    </>
  );
}
