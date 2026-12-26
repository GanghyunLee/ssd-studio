import { Download, ListTree, Table2 } from "lucide-react";
import { useState } from "react";
import { isAbortError } from "../../api";
import type { DbGrid, DbResult } from "../../api/studio";
import { Button } from "../ui/Button";
import { InlineError } from "../ui/Feedback";
import { DbAnalysis } from "./DbAnalysis";

function csvField(value: string | null) {
  const cell = value ?? "";
  const safe = /^[\t\n\r]|^[\s\p{Cc}\p{Cf}]*[=+@\-＝＋＠－]/u.test(cell) ? `'${cell}` : cell;
  return `"${safe.replaceAll('"', '""')}"`;
}

export function dbResultCsv(result: DbGrid) {
  return `\ufeff${[result.columns, ...result.rows].map((row) => row.map(csvField).join(",")).join("\r\n")}\r\n`;
}

interface CsvSaveWindow extends Window {
  showSaveFilePicker?: (options: {
    suggestedName: string;
    types: { description: string; accept: Record<string, string[]> }[];
  }) => Promise<{ createWritable: () => Promise<{ write: (data: Blob) => Promise<void>; close: () => Promise<void>; abort: () => Promise<void> }> }>;
}

async function download(result: DbGrid) {
  const content = new Blob([dbResultCsv(result)], { type: "text/csv;charset=utf-8" });
  const host: CsvSaveWindow = window;
  if (host.showSaveFilePicker) {
    const handle = await host.showSaveFilePicker({ suggestedName: "query-result.csv",
      types: [{ description: "CSV", accept: { "text/csv": [".csv"] } }] });
    const file = await handle.createWritable();
    try {
      await file.write(content);
      await file.close();
    } catch (error) {
      await file.abort().catch(() => undefined);
      throw error;
    }
    return;
  }

  const url = URL.createObjectURL(content);
  const link = document.createElement("a");
  link.href = url;
  link.download = "query-result.csv";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

export function DbResultTable({ result, previewTable, active = true, others = [], executedSql, edited }: {
  result: DbResult;
  previewTable?: string;
  active?: boolean;
  others?: { id: number; label: string; result: DbResult }[];
  executedSql?: string;
  edited?: boolean;
}) {
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<unknown>(null);

  async function save() {
    setSaving(true);
    setSaveError(null);
    try {
      await download(result);
    } catch (error) {
      if (!isAbortError(error)) setSaveError(error);
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <section className="ss-db__panel ss-db__results" aria-label="조회 결과">
        <header className="ss-db__panel-header">
          <h3><Table2 size={16} aria-hidden /> 조회 결과 <span>{result.rows.length.toLocaleString("ko-KR")}행</span></h3>
          <div className="ss-db__toolbar-actions">
            <DbAnalysis result={result} others={others} active={active} />
            <Button size="sm" busy={saving} icon={<Download size={14} aria-hidden />} onClick={() => void save()}>CSV 저장</Button>
          </div>
        </header>
        {executedSql && <details className="ss-db__hint">
          <summary>실행한 SQL{edited && " · 조회 후 편집기가 변경되었습니다"}</summary>
          <pre className="ss-db__confirmation-sql">{executedSql}</pre>
        </details>}
        {saveError !== null && <InlineError title="CSV를 저장하지 못했습니다" error={saveError} />}
        {result.truncated && <p role="status" className="ss-db__warning">
          행 수(최대 1,000행), 셀 또는 전체 크기 제한으로 일부 데이터가 잘렸습니다. CSV에는 표시된 데이터가 저장됩니다.
          {previewTable ? `전체 테이블은 스키마에서 ${previewTable}의 ‘테이블 내보내기’를 선택하세요.`
            : "‘SQL 결과 내보내기’는 현재 편집기의 SQL을 다시 실행합니다."}
        </p>}
        <GridTable grid={result} label="결과 표" />
        {result.rows.length === 0 && <p className="ss-db__hint">조건에 일치하는 행이 없습니다.</p>}
      </section>
      {(result.plan || result.plan_error) && <section className="ss-db__panel" aria-label="실행 계획">
        <header className="ss-db__panel-header"><h3><ListTree size={16} aria-hidden /> 실행 계획</h3></header>
        {result.plan_error && <InlineError title="실행 계획 조회 실패" error={new Error(result.plan_error)} />}
        {result.plan && <>
          {result.plan.truncated && <p role="status" className="ss-db__warning">실행 계획 일부만 표시합니다.</p>}
          <GridTable grid={result.plan} label="실행 계획 표" />
        </>}
      </section>}
    </>
  );
}

function GridTable({ grid, label }: { grid: DbGrid; label: string }) {
  return (
    <div className="ss-db__result-scroll" tabIndex={0} role="region" aria-label={`${label} 스크롤`}>
      <table className="ss-db__result-table" aria-label={label}>
        <thead><tr>{grid.columns.map((name, index) => <th scope="col" key={index}>{name}</th>)}</tr></thead>
        <tbody>
          {grid.rows.map((row, rowIndex) => <tr key={rowIndex}>
            {row.map((cell, columnIndex) => <td key={columnIndex}>
              {cell === null ? <span className="ss-db__null">NULL</span> : cell}
            </td>)}
          </tr>)}
        </tbody>
      </table>
    </div>
  );
}
