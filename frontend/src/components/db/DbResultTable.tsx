import { ArrowDown, ArrowUp, ChevronsUpDown, Copy, Download, ListTree, Pin, Table2 } from "lucide-react";
import { Dialog } from "../ui/Dialog";
import { memo, useEffect, useMemo, useRef, useState } from "react";
import { isAbortError } from "../../api";
import type { DbGrid, DbResult } from "../../api/studio";
import { Button } from "../ui/Button";
import { InlineError } from "../ui/Feedback";
import { DbAnalysis } from "./DbAnalysis";

function safeField(value: string | null) {
  const cell = value ?? "";
  return /^[\t\n\r]|^[\s\p{Cc}\p{Cf}]*[=+@\-＝＋＠－]/u.test(cell) ? `'${cell}` : cell;
}

function csvField(value: string | null) {
  const safe = safeField(value);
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

export function DbResultTable({ result, previewTable, active = true, others = [], executedSql, edited, elapsed }: {
  result: DbResult;
  previewTable?: string;
  active?: boolean;
  others?: { id: number; label: string; result: DbResult }[];
  executedSql?: string;
  edited?: boolean;
  elapsed?: number;
}) {
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<unknown>(null);

  const [filters, setFilters] = useState<Record<number, string>>({});
  const [pinned, pin] = useState<number | null>(null);
  const [sort, setSort] = useState<{ column: number; direction: 1 | -1 } | null>(null);
  const [range, select] = useState<{ start: Cell; end: Cell } | null>(null);
  const dragging = useRef(false);
  useEffect(() => {
    const stop = () => { dragging.current = false; };
    window.addEventListener("mouseup", stop, true);
    window.addEventListener("pointercancel", stop, true);
    window.addEventListener("blur", stop);
    return () => {
      window.removeEventListener("mouseup", stop, true);
      window.removeEventListener("pointercancel", stop, true);
      window.removeEventListener("blur", stop);
    };
  }, []);
  const [detail, showDetail] = useState<Cell | null>(null);
  const [notice, notify] = useState("");
  const filtered = Object.values(filters).some(Boolean);
  const view = useMemo(() => {
    const indices = result.columns.map((_, i) => i);
    if (pinned !== null) indices.unshift(...indices.splice(pinned, 1));
    const checks = Object.entries(filters).filter(([, value]) => value).map(([key, value]) =>
      ({ column: Number(key), term: value.toLowerCase() }));
    const rows = result.rows.filter((row) => checks.every(({ column, term }) =>
      (row[column] ?? "NULL").toLowerCase().includes(term)));
    if (sort) {
      const col = sort.column;
      const numbers = rows.every((row) => row[col] == null || /^[+-]?\d+(\.\d+)?(e[+-]?\d{1,9})?$/i.test(row[col]));
      rows.sort((a, b) => {
        const x = a[col], y = b[col];
        if (x == null || y == null) return x === y ? 0 : x == null ? 1 : -1;
        return sort.direction * (numbers ? compareNumbers(x, y) : x.localeCompare(y, "ko"));
      });
    }
    return { indices, columns: indices.map((i) => result.columns[i]!),
      rows: rows.map((row) => indices.map((i) => row[i] ?? null)), truncated: result.truncated };
  }, [result, filters, pinned, sort]);

  function clearSelection() {
    dragging.current = false;
    select(null);
    notify("");
    showDetail(null);
  }

  const top = range ? Math.min(range.start.row, range.end.row) : -1;
  const bottom = range ? Math.max(range.start.row, range.end.row) : -1;
  const left = range ? Math.min(range.start.col, range.end.col) : -1;
  const right = range ? Math.max(range.start.col, range.end.col) : -1;

  async function copy() {
    if (!range) return;
    const text = view.rows.slice(top, bottom + 1).map((row) => row.slice(left, right + 1)
      .map((value) => safeField(value).replace(/[\t\r\n]+/g, " ")).join("\t")).join("\r\n");
    try {
      await navigator.clipboard.writeText(text);
      notify("복사 완료");
    } catch {
      notify("복사 실패 · 클립보드 권한을 확인하세요.");
    }
  }

  async function save() {
    setSaving(true);
    setSaveError(null);
    try {
      await download(view);
    } catch (error) {
      if (!isAbortError(error)) setSaveError(error);
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      {(result.plan || result.plan_error) && <section className="ss-db__panel ss-db-plan" aria-label="실행 계획">
        <header className="ss-db__panel-header"><h3><ListTree size={16} aria-hidden /> 실행 계획</h3></header>
        {result.plan_error && <InlineError title="실행 계획 조회 실패" error={new Error(result.plan_error)} />}
        {result.plan && <>
          {result.plan.truncated && <p role="status" className="ss-db__warning">실행 계획 일부만 표시합니다.</p>}
          <GridTable grid={result.plan} label="실행 계획 표" />
        </>}
      </section>}
      <section className="ss-db__panel ss-db__results" aria-label="조회 결과">
        <header className="ss-db__panel-header">
          <h3><Table2 size={16} aria-hidden /> 조회 결과 <span>{filtered && `${view.rows.length} / `}{result.rows.length.toLocaleString("ko-KR")}행</span>
            {elapsed !== undefined && <span> · {(elapsed / 1000).toFixed(2)}초</span>}</h3>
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
        <div className="ss-db__toolbar-actions ss-db__hint">
          <Button size="sm" disabled={!range} onClick={() => void copy()} icon={<Copy size={13} aria-hidden />}>범위 복사</Button>
          <Button size="sm" disabled={!range} onClick={() => showDetail(range!.end)}>셀 상세</Button>
          <Button size="sm" disabled={!filtered && pinned === null && !sort} onClick={() => {
            clearSelection(); setFilters({}); setSort(null); pin(null);
          }}>표 초기화</Button>
          <span role="status">{notice || (range ? `${bottom-top+1}행 × ${right-left+1}열` : "드래그 또는 Shift+클릭으로 범위 선택")}</span>
        </div>
        {filtered && <span className="ss-db__hint">CSV는 필터 결과를 저장합니다. 분석·비교는 필터 전 조회 결과를 사용합니다.</span>}
        <div className="ss-db__result-scroll" tabIndex={0} role="region" aria-label="결과 표 스크롤"
          onKeyDown={(event) => {
            if (event.target !== event.currentTarget) return;
            if (range && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "c") {
              event.preventDefault(); void copy();
            } else if (event.key === "Escape") clearSelection();
            else if (range && event.key === "Enter") {
              event.preventDefault();
              showDetail(range.end);
            }
            else if (view.rows.length && ["ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight"].includes(event.key)) {
              event.preventDefault();
              const end = { row: 0, col: 0 };
              if (range) {
                const { row, col } = range.end;
                const dr = event.key === "ArrowUp" ? -1 : event.key === "ArrowDown" ? 1 : 0;
                const dc = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
                end.row = Math.max(0, Math.min(view.rows.length - 1, row + dr));
                end.col = Math.max(0, Math.min(view.columns.length - 1, col + dc));
              }
              select({ start: event.shiftKey && range ? range.start : end, end });
              notify("");
              event.currentTarget.querySelector(`tbody tr:nth-child(${end.row + 1}) td:nth-child(${end.col + 1})`)
                ?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
            }
          }}>
          <table className="ss-db__result-table ss-db-grid" aria-label="결과 표" data-pin={pinned !== null}>
            <thead><tr>{view.indices.map((column) => {
              const name = result.columns[column];
              const direction = sort?.column === column ? sort.direction : null;
              const Icon = direction === 1 ? ArrowUp : direction === -1 ? ArrowDown : ChevronsUpDown;
              return <th key={column} scope="col" aria-sort={direction === 1 ? "ascending" : direction === -1 ? "descending" : undefined}>
                <div>
                  <button type="button" aria-label={name + " 정렬"} onClick={() => {
                    clearSelection();
                    setSort(direction === -1 ? null : { column, direction: direction ? -1 : 1 });
                  }}>{name}<Icon size={13} aria-hidden /></button>
                  <button type="button" title="첫 열로 고정" aria-label={name + " 고정"} aria-pressed={pinned === column}
                    onClick={() => { clearSelection(); pin(pinned === column ? null : column); }}><Pin size={13} aria-hidden /></button>
                </div>
                <input type="search" className="ss-input" aria-label={name + " 필터"} placeholder="포함 검색"
                  value={filters[column] ?? ""} onChange={(e) => {
                    clearSelection(); setFilters({ ...filters, [column]: e.target.value });
                  }} />
              </th>;
            })}</tr></thead>
            <tbody onMouseDown={(event) => {
              if (event.button !== 0) return;
              const end = locate(event.target);
              if (!end) return;
              dragging.current = true;
              event.preventDefault();
              event.currentTarget.closest<HTMLElement>("[role=region]")?.focus({ preventScroll: true });
              notify("");
              select({ start: event.shiftKey && range ? range.start : end, end });
            }} onMouseOver={(event) => {
              if (!dragging.current || event.buttons !== 1 || !range) return;
              const end = locate(event.target);
              if (end) select({ start: range.start, end });
            }} onDoubleClick={(event) => showDetail(locate(event.target))}>
              {view.rows.map((row, r) => <ResultRow key={r} row={row}
                left={r >= top && r <= bottom ? left : -1} right={r >= top && r <= bottom ? right : -1} />)}
            </tbody>
          </table>
        </div>
        {!view.rows.length && <p className="ss-db__hint">조건에 일치하는 행이 없습니다.</p>}
        {active && detail && <Dialog title="셀 상세" onClose={() => showDetail(null)}>
          <p>{detail.row + 1}행 · {view.columns[detail.col]}</p>
          <pre className="ss-db__confirmation-sql">{view.rows[detail.row]![detail.col] ?? "NULL"}</pre>
          {result.truncated && <span className="ss-db__hint">표시 한도로 잘린 값일 수 있습니다.</span>}
        </Dialog>}
      </section>
    </>
  );
}

interface Cell { row: number; col: number }

function locate(target: EventTarget): Cell | null {
  const cell = target instanceof Element ? target.closest("td") : null;
  const row = cell?.closest("tr");
  return row && cell ? { row: row.sectionRowIndex, col: cell.cellIndex } : null;
}

// Dragging a selection should not re-render unrelated rows in a large result.
const ResultRow = memo(function ResultRow({ row, left, right }: {
  row: (string | null)[]; left: number; right: number;
}) {
  return <tr>{row.map((value, c) =>
    <td key={c} data-selected={c >= left && c <= right || undefined}>
      {value === null ? <span className="ss-db__null">NULL</span> : value}
    </td>)}</tr>;
});

// Avoid rounding large identifiers and decimal values through Number.
function compareNumbers(a: string, b: string) {
  function parts(value: string) {
    const [mantissa = "", exponent = "0"] = value.replace(/^[+-]/, "").split(/e/i);
    const [whole = "", fraction = ""] = mantissa.split(".");
    const digits = (whole + fraction).replace(/^0+/, "");
    const sign = !digits ? 0 : value.startsWith("-") ? -1 : 1;
    return { sign, digits, scale: digits.length - fraction.length + Number(exponent) };
  }
  const x = parts(a), y = parts(b);
  const width = Math.max(x.digits.length, y.digits.length);
  return x.sign - y.sign || x.sign * (x.scale - y.scale ||
    x.digits.padEnd(width, "0").localeCompare(y.digits.padEnd(width, "0")));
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
