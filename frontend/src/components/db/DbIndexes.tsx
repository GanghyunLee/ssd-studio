import { KeyRound, X } from "lucide-react";
import { useId, useState } from "react";
import type { DbKey } from "../../api/studio";
import { useStudioDeps } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { InlineError } from "../ui/Feedback";

interface Props {
  sourceId: string;
  table: string;
  locked: boolean;
}

export function DbIndexes({ sourceId, table, locked }: Props) {
  const { api } = useStudioDeps();
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const { data, error, status, reload } = useResource(open ? table : null,
    (signal) => api.inspectDbIndexes(sourceId, table, signal));

  return (
    <>
      <Button size="sm" icon={open ? <X size={14} aria-hidden /> : <KeyRound size={14} aria-hidden />}
        aria-label={open ? "키·인덱스 닫기" : undefined} title={open ? "키·인덱스 닫기" : undefined}
        disabled={locked} aria-expanded={open} aria-controls={panelId} onClick={() => setOpen(!open)}>
        {open ? undefined : "키·인덱스 보기"}
      </Button>
      <div id={panelId} className="ss-db__indexes" role="region" aria-label="키·인덱스" tabIndex={0} hidden={!open}>
        {open && status === "loading" && <p className="ss-db__hint" role="status">키·인덱스 불러오는 중…</p>}
        {error != null && <InlineError error={error} onRetry={locked ? undefined : reload} />}
        {data && <>
          {data.truncated && <p className="ss-db__warning" role="status">
            조회 한도나 지원 범위로 인해 일부 키 또는 인덱스가 생략되었습니다.
          </p>}
          {(data.primary_key || !data.truncated) && <div>
            <h5>기본 키</h5>
            {data.primary_key ? <KeyDetail dbKey={data.primary_key} /> : <p className="ss-db__hint">기본 키가 없습니다.</p>}
          </div>}
          {(data.unique_keys.length > 0 || !data.truncated) && <div>
            <h5>고유 제약 조건</h5>
            {data.unique_keys.length > 0 ? data.unique_keys.map((key) => <KeyDetail key={key.name} dbKey={key} />)
              : <p className="ss-db__hint">고유 제약 조건이 없습니다.</p>}
          </div>}
          {(data.indexes.length > 0 || !data.truncated) && <div>
            <h5>인덱스</h5>
            {data.indexes.length > 0 ? data.indexes.map(({ name, unique, columns }) => <div key={name}>
              <strong>{name}</strong>
              <p className="ss-db__hint">{unique == null ? "고유 여부 미확인" : unique ? "고유" : "비고유"}</p>
              <ol aria-label={`${name} 열`}>
                {columns.map(({ column, direction }) => <li key={column}>
                  <code>{column}</code> <span className="ss-db__hint">{direction ?? "방향 미확인"}</span>
                </li>)}
              </ol>
            </div>) : <p className="ss-db__hint">인덱스가 없습니다.</p>}
          </div>}
        </>}
      </div>
    </>
  );
}

function KeyDetail({ dbKey: { name, columns, index_name } }: { dbKey: DbKey }) {
  return <div>
    <strong>{name}</strong>
    <ol aria-label={`${name} 열`}>{columns.map((column) => <li key={column}><code>{column}</code></li>)}</ol>
    {index_name && <p className="ss-db__hint">지원 인덱스 <code>{index_name}</code></p>}
  </div>;
}
