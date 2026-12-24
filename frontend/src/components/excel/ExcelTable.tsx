import { useRef, useState, type ReactNode } from "react";
import type { ExcelResult } from "../../api/studio";
import { useResource } from "../../state/useResource";
import { InlineError } from "../ui/Feedback";

export type LoadPage = (id: string, offset: number, limit: number, signal: AbortSignal) => Promise<ExcelResult>;
const count = new Intl.NumberFormat("ko-KR");
const preference = "ssd-studio.excel.pageSize";
const sizes = [10, 25, 50, 100, 250, 500];
const rowHeight = 28;

function savedSize() {
  try {
    const raw = localStorage.getItem(preference);
    if (raw === "all") return 0;
    if (sizes.includes(Number(raw))) return Number(raw);
  } catch { /* Storage can be disabled. */ }
  return 500;
}

function PageRows({ result, offset, size, start, end, loadPage, continuous }: {
  result: ExcelResult;
  offset: number;
  size: number;
  start: number;
  end: number;
  loadPage?: LoadPage;
  continuous: boolean;
}) {
  const local = Math.min(offset + size, result.total) <= result.rows.length || !loadPage;
  const page = useResource(local ? null : `${offset}:${size}`, async (signal) => {
    const next = await loadPage!(result.id, offset, size, signal);
    if (next.id !== result.id || next.book_id !== result.book_id || next.offset !== offset ||
        next.total !== result.total || next.rows.length !== Math.min(size, result.total - offset)) {
      throw new Error("조회 결과가 일치하지 않습니다. 다시 조회하세요.");
    }
    return next.rows;
  });
  const rows = local ? result.rows.slice(start, end) : page.data?.slice(start - offset, end - offset);
  if (!rows) {
    return <tr><td colSpan={result.columns.length} style={{ height: (end - start) * rowHeight }}>
      {page.error ? <InlineError error={page.error} onRetry={page.reload} /> : <span role="status">불러오는 중…</span>}
    </td></tr>;
  }
  return rows.map((row, index) => (
    <tr key={start + index} className={continuous ? "excel-continuous-row" : undefined}>
      {result.columns.map((_, column) => {
        const value = row[column];
        const text = value == null ? "" : String(value);
        return <td key={column} className={typeof value === "number" ? "excel-result-number" : undefined}>
          {continuous ? <span title={text}>{text}</span> : text}
        </td>;
      })}
    </tr>
  ));
}

export function ExcelTable({ result, loadPage }: { result: ExcelResult; loadPage?: LoadPage }) {
  const scroll = useRef<HTMLDivElement>(null);
  const [preferred, setPreferred] = useState(savedSize);
  const [offset, setOffset] = useState(0);
  const pageable = !!(result.page_size && loadPage);
  const total = pageable ? result.total : result.rows.length;
  const max = result.page_size || Math.max(1, total);
  const showControls = pageable && total > Math.min(10, max);
  const continuous = showControls && preferred === 0;
  const size = pageable ? Math.min(preferred || 100, max) : max;
  const start = continuous ? Math.max(0, offset - 6) : offset;
  const end = Math.min(total, continuous ? offset + 24 : offset + size);
  const pages: ReactNode[] = [];
  for (let i = Math.floor(start / size) * size; i < end; i += size) {
    pages.push(<PageRows key={i} result={result} loadPage={loadPage} continuous={continuous}
      offset={i} size={size} start={Math.max(i, start)} end={Math.min(i + size, end)} />);
  }

  function jump(next: number) {
    setOffset(next);
    if (scroll.current) scroll.current.scrollTop = 0;
  }

  function spacer(length: number) {
    return length > 0 && <tr aria-hidden="true"><td className="excel-scroll-space"
      colSpan={result.columns.length} style={{ height: length * rowHeight }} /></tr>;
  }

  return <>
    {showControls && (
      <div className="excel-pages" role="group" aria-label="표 보기 설정">
        <label>표시 행
          <select className="ss-select" value={preferred === 0 ? "all" : preferred >= max ? 500 : preferred} onChange={(event) => {
            const value = event.target.value;
            setPreferred(value === "all" ? 0 : Number(value));
            try { localStorage.setItem(preference, value); } catch { /* Keep the current view. */ }
            jump(0);
          }}>
            {sizes.filter((n) => n < max).map((n) => <option key={n} value={n}>{n}행</option>)}
            <option value={500}>기본 ({max}행)</option>
            <option value="all">전체 (연속 스크롤)</option>
          </select>
        </label>
        {!continuous && <span aria-live="polite">{count.format(start + 1)}–{count.format(end)}행</span>}
        {!continuous && total > size && <>
          <button type="button" className="excel-result-insert" disabled={start === 0}
            onClick={() => jump(start - size)}>이전</button>
          <label><input type="number" min={1} max={Math.ceil(total / size)} aria-label="페이지 번호"
            className="ss-input" title="페이지 번호를 입력하고 Enter" key={start} defaultValue={start / size + 1}
            onKeyDown={(event) => {
              if (event.key !== "Enter") return;
              event.preventDefault();
              const input = event.currentTarget;
              if (input.value && input.reportValidity()) jump((input.valueAsNumber - 1) * size);
            }}
            onBlur={(event) => { event.currentTarget.value = String(start / size + 1); }} />
            / {count.format(Math.ceil(total / size))}
          </label>
          <button type="button" className="excel-result-insert" disabled={end === total}
            onClick={() => jump(end)}>다음</button>
        </>}
      </div>
    )}
    {!pageable && total < result.total && (
      <p className="excel-result-note">전체 {count.format(result.total)}행 중 처음 {count.format(total)}행 표시</p>
    )}
    {total === 0 && <p className="excel-result-note">표시할 행이 없습니다.</p>}
    {result.columns.length > 0 && (
      <div ref={scroll} className="excel-result-scroll excel-result-table" role="region" tabIndex={0}
        aria-label="결과 표 스크롤 영역" onScroll={(event) => {
          if (continuous) {
            const row = Math.max(0, Math.floor(event.currentTarget.scrollTop / rowHeight));
            setOffset(Math.min(total - 1, row - row % 4));
          }
        }}>
        <ResultTable result={result}>
          <tbody>
            {continuous && spacer(start)}
            {pages}
            {continuous && spacer(total - end)}
          </tbody>
        </ResultTable>
      </div>
    )}
  </>;
}

const minWidth = 64;
const maxWidth = 2048;

function ResultTable({ result, children }: { result: ExcelResult; children: ReactNode }) {
  const header = useRef<HTMLTableRowElement>(null);
  const drag = useRef<{ pointerId: number; start: number; widths: number[] } | null>(null);
  const [widths, setWidths] = useState<number[] | null>(null);

  // Keep content-based sizing until the first resize, then lock the other columns.
  function currentWidths() {
    return widths ?? Array.from(header.current!.cells, (cell) => cell.getBoundingClientRect().width);
  }

  function resize(initial: number[], index: number, delta: number) {
    const next = initial.slice();
    next[index] = Math.max(minWidth, Math.min(maxWidth, initial[index]! + delta));
    setWidths(next);
  }

  return (
    <table aria-label={result.sheet ? `${result.sheet} 결과 표` : "결과 표"}
      className={widths ? "excel-result-fixed" : undefined}
      style={widths ? { width: widths.reduce((a, b) => a + b, 0) } : undefined}>
      {widths && <colgroup>{widths.map((width, index) => <col key={index} style={{ width }} />)}</colgroup>}
      <thead>
        <tr ref={header}>{result.columns.map((column, index) => {
          const address = result.column_addresses?.[index];
          return (
            <th key={index} scope="col">
              {address && <span className="excel-result-address" title={`원본 열 ${address}`}>{address}</span>}
              {address && column && " "}
              {column || (!address && "이름 없음")}
              <span className="excel-result-resizer" role="separator" aria-orientation="vertical"
                tabIndex={0} title="드래그하거나 좌우 방향키로 열 너비 조절"
                aria-label={`${address || index + 1}열 너비 조절`}
                aria-valuemin={minWidth} aria-valuemax={maxWidth} aria-valuenow={widths?.[index]}
                onPointerDown={(event) => {
                  if (event.button !== 0 || drag.current) return;
                  event.currentTarget.setPointerCapture(event.pointerId);
                  drag.current = { pointerId: event.pointerId, start: event.clientX, widths: currentWidths() };
                }}
                onPointerMove={(event) => {
                  const active = drag.current;
                  if (active && active.pointerId === event.pointerId) {
                    resize(active.widths, index, event.clientX - active.start);
                  }
                }}
                onLostPointerCapture={(event) => {
                  if (drag.current?.pointerId === event.pointerId) drag.current = null;
                }}
                onKeyDown={(event) => {
                  if (event.key === "Home" || event.key === "End") {
                    event.preventDefault();
                    const target = event.key === "Home" ? 0 : result.columns.length - 1;
                    header.current?.cells[target]?.querySelector<HTMLElement>(".excel-result-resizer")?.focus();
                    return;
                  }
                  if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
                  event.preventDefault();
                  resize(currentWidths(), index, event.key === "ArrowLeft" ? -8 : 8);
                }} />
            </th>
          );
        })}</tr>
      </thead>
      {children}
    </table>
  );
}
