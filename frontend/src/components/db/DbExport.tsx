import { Download, ExternalLink, FolderOpen } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ApiError } from "../../api";
import type { DbExportStatus, DbSchema, DbSource } from "../../api/studio";
import { useBootstrap } from "../../state/catalog";
import { useStudioDeps } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { cleanPath } from "../paths";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import type { DbParametersMap } from "./DbParameters";

export interface ExportTable {
  name: string;
  columns: DbSchema["columns"];
}

function tableSql(source: DbSource, table: ExportTable, column: string, year: string) {
  const quote = source.engine === "mysql" ? "`" : '"';
  const identifier = (name: string) => quote + name.replaceAll(quote, quote + quote) + quote;
  const target = source.oracle_scoped ? table.name.split(".").map(identifier).join(".") : identifier(table.name);
  const select = `SELECT * FROM ${target}`;
  if (!column) return select;
  if (!/^[1-9]\d{3}$/.test(year) || Number(year) >= 9999) return null;
  const field = identifier(column);
  return `${select} WHERE ${field} >= DATE '${year}-01-01' AND ${field} < DATE '${Number(year) + 1}-01-01'`;
}

export function DbExportDialog({ source, label, table, sql, parameters, workspacePath, initialFormat, onClose, onStarted, onStartError }: {
  source: DbSource;
  label: string;
  table: ExportTable | null;
  sql: string;
  parameters?: DbParametersMap;
  workspacePath: string;
  initialFormat?: DbExportStatus["format"];
  onClose: () => void;
  onStarted: (job: DbExportStatus) => void;
  onStartError: () => void;
}) {
  const { api } = useStudioDeps();
  const { host } = useBootstrap();
  const [column, setColumn] = useState("");
  const [year, setYear] = useState(String(new Date().getFullYear()));
  const [format, setFormat] = useState<DbExportStatus["format"]>(initialFormat ?? "csv");
  const [folder, setFolder] = useState(workspacePath);
  const [error, setError] = useState<unknown>(null);
  const [starting, setStarting] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const picker = useRef<AbortController | null>(null);
  useEffect(() => () => picker.current?.abort(), []);
  const dates = table?.columns.filter(({ type }) => /^(date|datetime|timestamp)\b/i.test(type)) ?? [];
  const input = table ? tableSql(source, table, column, year) : sql;
  const draft = useResource(input, async (signal) => {
    const next = await api.createDbExportDraft(source.id, input!, signal, parameters);
    if (next.source_id !== source.id) throw new Error("선택한 소스의 SQL을 다시 확인하세요.");
    return next;
  });
  const path = cleanPath(folder);

  async function browse() {
    const controller = new AbortController();
    picker.current = controller;
    setBrowsing(true);
    setError(null);
    try {
      const result = await api.pickFolder(path ? { initial: path } : {}, controller.signal);
      if (result.path && !controller.signal.aborted) setFolder(result.path);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure);
    } finally {
      setBrowsing(false);
    }
  }

  async function start() {
    if (!draft.data || !path || starting || browsing) return;
    setStarting(true);
    setError(null);
    try {
      const job = await api.startDbExport(source.id, draft.data.id, format, path);
      onStarted(job);
    } catch (failure) {
      setError(failure);
      setStarting(false);
      // The server may have accepted the request even if the response was lost.
      // Keep the single-use draft so a retry cannot duplicate a finished export.
      onStartError();
    }
  }

  return <Dialog title="데이터 내보내기" size="lg" closeDisabled={starting} onClose={onClose} footer={<>
    <Button variant="ghost" disabled={starting} onClick={onClose}>취소</Button>
    <Button variant="primary" icon={<Download size={15} aria-hidden />} busy={starting}
      disabled={browsing || !path || !draft.data || !!draft.error} onClick={() => void start()}>내보내기 시작</Button>
  </>}>
    <div className="ss-db__export">
      <p className="ss-db__confirmation-source"><strong>데이터 소스</strong> {label}{table && ` · ${table.name}`}</p>
      {table && <div className="ss-db__export-row">
        <label className="ss-db__field">내보낼 범위
          <select className="ss-select" value={column} disabled={starting} onChange={(e) => setColumn(e.target.value)}>
            <option value="">테이블 전체</option>
            {dates.map(({ name }) => <option key={name} value={name}>{name} 기준 연도</option>)}
          </select>
        </label>
        {column && <label className="ss-db__field">연도
          <input className="ss-input" value={year} inputMode="numeric" maxLength={4} disabled={starting}
            onChange={(e) => setYear(e.target.value)} />
        </label>}
      </div>}
      {table && !dates.length && <p className="ss-db__hint">불러온 열 중 날짜 형식의 열이 없습니다. 다른 조건은 SQL 편집기에서 지정하세요.</p>}
      <label className="ss-db__field">파일 형식
        <select className="ss-select" disabled={starting} value={format}
          onChange={(e) => setFormat(e.target.value === "csv" ? "csv" : "jsonl")}>
          <option value="csv">CSV · Excel용 UTF-8</option>
          <option value="jsonl">JSONL · 행마다 JSON 객체</option>
        </select>
      </label>
      <p className="ss-db__hint">{format === "csv"
        ? "NULL은 빈칸으로 저장하며 수식으로 읽힐 수 있는 값 앞에는 작은따옴표를 붙입니다."
        : "값을 문자열 또는 null로 저장합니다. 열 이름은 모두 달라야 합니다."}</p>
      <div className="ss-db__export-row">
        <label className="ss-db__field">저장 폴더
          <input className="ss-input" value={folder} placeholder="기존 폴더의 절대 경로" autoComplete="off"
            readOnly={browsing || starting} onChange={(e) => setFolder(e.target.value)} />
        </label>
        {host.os.toLowerCase() === "windows" && <Button busy={browsing} disabled={starting}
          icon={<FolderOpen size={15} aria-hidden />} onClick={() => void browse()}>찾아보기…</Button>}
      </div>
      {workspacePath && path === workspacePath && <p className="ss-db__hint">
        현재 Workspace에 저장합니다. 민감한 데이터는 Git에 포함되지 않도록 주의하세요.
      </p>}
      <p className="ss-db__hint">아래 SQL을 새로 실행해 모든 결과를 새 파일에 저장합니다. SQL에 적힌 행 제한은 유지됩니다.</p>
      {!input ? <p role="alert">1000~9998 사이의 연도를 입력하세요.</p>
        : draft.error ? <InlineError error={draft.error} onRetry={draft.reload} />
          : draft.data ? <pre className="ss-db__confirmation-sql">{draft.data.sql}</pre>
            : <p role="status">SQL 검증 중…</p>}
      {error != null && <InlineError error={error} />}
    </div>
  </Dialog>;
}

const states = {
  running: "내보내는 중", cancelling: "취소 중", cancelled: "내보내기 취소됨",
  completed: "내보내기 완료", failed: "내보내기 실패",
};

export function useDbExport(sourceId: string) {
  const { api } = useStudioDeps();
  // undefined until the first status check, null when the source has no export.
  const [job, setJob] = useState<DbExportStatus | null>();
  const [error, setError] = useState<unknown>(null);
  const [cancelling, setCancelling] = useState(false);
  const [retry, setRetry] = useState(0);
  const reload = () => setRetry((n) => n + 1);

  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    async function poll() {
      try {
        const next = await api.getDbExport(sourceId, controller.signal);
        if (controller.signal.aborted) return;
        if (next && next.source_id !== sourceId) throw new Error("내보내기 소스를 다시 확인하세요.");
        setJob(next);
        setError(null);
        if (next?.state === "running" || next?.state === "cancelling") timer = window.setTimeout(poll, 1000);
      } catch (failure) {
        if (!controller.signal.aborted) {
          if (failure instanceof ApiError && failure.status === 404) {
            setJob(null);
            setError(new Error("소스 목록을 새로 고친 뒤 다시 선택하세요."));
            return;
          }
          setError(failure);
          timer = window.setTimeout(poll, 5000);
        }
      }
    }
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [api, sourceId, retry]);

  async function cancel() {
    if (!job || cancelling) return;
    setCancelling(true);
    try {
      setJob(await api.cancelDbExport(job.id));
      reload();
    } catch (failure) {
      setError(failure);
    } finally {
      setCancelling(false);
    }
  }

  function started(next: DbExportStatus) {
    setJob(next);
    reload();
  }

  const busy = job?.state === "running" || job?.state === "cancelling";
  return { job, busy, error, cancelling, cancel, reload, started };
}

function ExportFileActions({ jobId }: { jobId: string }) {
  const { api } = useStudioDeps();
  const { host } = useBootstrap();
  const [opening, setOpening] = useState<"default" | "explorer" | null>(null);
  const [error, setError] = useState<unknown>(null);
  if (host.os.toLowerCase() !== "windows") return null;

  async function open(app: "default" | "explorer") {
    setOpening(app);
    setError(null);
    try {
      await api.openDbExport(jobId, app);
    } catch (failure) {
      setError(failure);
    } finally {
      setOpening(null);
    }
  }

  return <>
    <div className="ss-db__export-row">
      <Button size="sm" icon={<ExternalLink size={14} aria-hidden />} disabled={!!opening}
        busy={opening === "default"} onClick={() => void open("default")}>파일 열기</Button>
      <Button size="sm" icon={<FolderOpen size={14} aria-hidden />} disabled={!!opening}
        busy={opening === "explorer"} onClick={() => void open("explorer")}>탐색기에서 보기</Button>
    </div>
    {error != null && <InlineError error={error} />}
  </>;
}

export function DbExportProgress({ job, error, cancelling, cancel, reload }: ReturnType<typeof useDbExport>) {
  if (!job && !error) return null;
  return <section className="ss-db__panel ss-db__export" aria-label="내보내기 상태">
    {job && <>
      <div className="ss-db__panel-header">
        <strong role="status">{states[job.state]} · {job.format.toUpperCase()}</strong>
        {job.state === "running" && <Button size="sm" busy={cancelling} onClick={() => void cancel()}>내보내기 취소</Button>}
      </div>
      <span>{job.rows.toLocaleString("ko-KR")}행 · {job.bytes.toLocaleString("ko-KR")}바이트</span>
      {job.path && <code>{job.path}</code>}
      {job.state === "completed" && job.path && <ExportFileActions key={job.id} jobId={job.id} />}
      {job.error && <p role="alert" className="ss-db__warning">{job.error}</p>}
    </>}
    {error != null && <InlineError title="내보내기 상태를 확인하지 못했습니다" error={error}
      onRetry={reload} />}
  </section>;
}
