import { ArrowLeft, ArrowRight, Network } from "lucide-react";
import { useState } from "react";
import { useStudioDeps } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import "./DbRelations.css";

interface Props {
  sourceId: string;
  table: string;
  locked: boolean;
}

export function DbRelations({ sourceId, table, locked }: Props) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button size="sm" icon={<Network size={14} aria-hidden />} disabled={locked}
        onClick={() => setOpen(true)}>관계도 보기</Button>
      {open && <RelationsDialog sourceId={sourceId} table={table} onClose={() => setOpen(false)} />}
    </>
  );
}

function RelationsDialog({ sourceId, table, onClose }: Omit<Props, "locked"> & { onClose: () => void }) {
  const { api } = useStudioDeps();
  const { data, status, error, reload } = useResource(sourceId, (signal) => api.inspectDbRelations(sourceId, signal));
  const edges = data?.relations.filter((r) => r.table === table || r.referenced_table === table);
  return (
    <Dialog title="테이블 관계도 (ERD)" description="화살표는 외래 키에서 참조하는 열을 가리킵니다."
      size="lg" onClose={onClose}>
      {status === "loading" && <p role="status">외래 키를 불러오는 중…</p>}
      {error != null && <InlineError error={error} onRetry={reload} />}
      {edges && edges.length === 0 && <p>{table}에 연결된 외래 키를 찾지 못했습니다.</p>}
      {edges && edges.length > 0 && <ul className="ss-db-erd" aria-label={`${table} 외래 키`}>
        {edges.map((edge, index) => {
          const outgoing = edge.table === table;
          const Arrow = outgoing ? ArrowRight : ArrowLeft;
          return <li key={index}>
            <div><strong>{table}</strong><code>{outgoing ? edge.column : edge.referenced_column}</code></div>
            <Arrow role="img" aria-label={outgoing ? "참조함" : "참조됨"} />
            <div><strong>{outgoing ? edge.referenced_table : edge.table}</strong>
              <code>{outgoing ? edge.referenced_column : edge.column}</code></div>
          </li>;
        })}
      </ul>}
      {data?.truncated && <p role="status">외래 키가 많아 일부 관계가 생략되었습니다.</p>}
    </Dialog>
  );
}
