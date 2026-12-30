import { memo, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import type { ExcelResult } from "../../api/studio";
import { useResource } from "../../state/useResource";
import { InlineError } from "../ui/Feedback";
import {
  bounds, copyTableText, ExcelCopyButton, readPage, useExcelCopy,
  type BuildText, type LoadPage, type Row, type Selection,
} from "./excelCopy";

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

// Dragging across a large table should only repaint rows whose highlight changed.
const DataRow = memo(function DataRow({ row, index, continuous, left, right }: {
  row: Row; index: number; continuous: boolean; left: number; right: number;
}) {
  return <tr className={continuous ? "excel-continuous-row" : undefined}>
    {row.map((value, column) => {
      const text = value == null ? "" : String(value);
      return <td key={column} data-row={index} data-selected={(column >= left && column <= right) || undefined}
        className={typeof value === "number" ? "excel-result-number" : undefined}>
        {continuous ? <span title={text}>{text}</span> : text}
      </td>;
    })}
  </tr>;
});

function PageRows({ result, offset, size, start, end, loadPage, continuous, selected }: {
  result: ExcelResult;
  offset: number;
  size: number;
  start: number;
  end: number;
  loadPage?: LoadPage;
  continuous: boolean;
  selected: ReturnType<typeof bounds> | null;
}) {
  const local = Math.min(offset + size, result.total) <= result.rows.length || !loadPage;
  const page = useResource(local ? null : `${offset}:${size}`, signal => readPage(result, loadPage, offset, size, signal));
  const rows = local ? result.rows.slice(start, end) : page.data?.slice(start - offset, end - offset);
  if (!rows) {
    return <tr><td colSpan={result.columns.length} style={{ height: (end - start) * rowHeight }}>
      {page.error ? <InlineError error={page.error} onRetry={page.reload} /> : <span role="status">불러오는 중…</span>}
    </td></tr>;
  }
  return rows.map((row, i) => {
    const index = start + i;
    const active = selected && index >= selected.top && index <= selected.bottom;
    return <DataRow key={index} row={row} index={index} continuous={continuous}
      left={active ? selected.left : -1} right={active ? selected.right : -1} />;
  });
}

export const ExcelTable = memo(function ExcelTable({ result, loadPage }: { result: ExcelResult; loadPage?: LoadPage }) {
  const scroll = useRef<HTMLDivElement>(null);
  const pageInput = useRef<HTMLInputElement>(null);
  const [preferred, setPreferred] = useState(savedSize);
  const [offset, setOffset] = useState(0);
  const remote = !!(result.page_size && loadPage);
  const pageable = remote || result.rows.length > 500;
  const total = remote ? result.total : result.rows.length;
  const max = result.page_size || Math.max(1, Math.min(500, total));
  const showControls = pageable && total > Math.min(10, max);
  const continuous = showControls && preferred === 0;
  const size = pageable ? Math.min(preferred || 100, max) : max;
  const [selection, setSelection] = useState<Selection | null>(null);
  const selected = selection && bounds(selection);
  const dragging = useRef<number | null>(null);
  const clipboard = useExcelCopy();
  const full = { anchor: { row: -1, column: 0 }, focus: { row: result.total - 1, column: result.columns.length - 1 } };
  const complete = remote || total === result.total;
  useEffect(() => {
    function stop() { dragging.current = null; }
    window.addEventListener("pointerup", stop);
    window.addEventListener("pointercancel", stop);
    window.addEventListener("blur", stop);
    return () => {
      window.removeEventListener("pointerup", stop);
      window.removeEventListener("pointercancel", stop);
      window.removeEventListener("blur", stop);
    };
  }, []);

  function tableText(cells: Selection): BuildText {
    return (signal, progress) => copyTableText(result, loadPage, signal, cells, progress);
  }
  const start = continuous ? Math.max(0, offset - 6) : offset;
  const end = Math.min(total, continuous ? offset + 24 : offset + size);
  const pages: ReactNode[] = [];
  for (let i = Math.floor(start / size) * size; i < end; i += size) {
    pages.push(<PageRows key={i} result={result} loadPage={loadPage} continuous={continuous} selected={selected}
      offset={i} size={size} start={Math.max(i, start)} end={Math.min(i + size, end)} />);
  }

  // Keep the current row in view when switching between pages and continuous scrolling.
  useLayoutEffect(() => {
    if (scroll.current) scroll.current.scrollTop = continuous ? offset * rowHeight : 0;
  }, [continuous, size]);

  useLayoutEffect(() => {
    if (pageInput.current) pageInput.current.value = String(start / size + 1);
  }, [start, size]);

  function jump(next: number) {
    setSelection(null);
    clipboard.clear();
    setOffset(next);
    if (scroll.current) scroll.current.scrollTop = 0;
  }

  function spacer(length: number) {
    return length > 0 && <tr aria-hidden="true"><td className="excel-scroll-space"
      colSpan={result.columns.length} style={{ height: length * rowHeight }} /></tr>;
  }

  return <>
    <div className="excel-pages excel-copy" role="group" aria-label="표 복사">
      <ExcelCopyButton clipboard={clipboard} label="선택 복사" build={selection && tableText(selection)} />
      <ExcelCopyButton clipboard={clipboard} label="전체 표 복사" build={complete ? tableText(full) : null} />
      {clipboard.cancel && <button type="button" className="excel-result-insert" onClick={clipboard.cancel}>복사 취소</button>}
      <span role={clipboard.error ? "alert" : "status"}>{clipboard.message || (selected ?
        `${count.format(selected.bottom - selected.top + 1)}행 × ${count.format(selected.right - selected.left + 1)}열 선택`
        : "셀을 드래그한 뒤 Ctrl+C")}</span>
    </div>
    {showControls && (
      <div className="excel-pages" role="group" aria-label="표 보기 설정">
        <label>표시 행
          <select className="ss-select" value={preferred === 0 ? "all" : preferred >= max ? 500 : preferred} onChange={(event) => {
            const value = event.target.value;
            const next = value === "all" ? 0 : Number(value);
            const pageSize = Math.min(next, max);
            setPreferred(next);
            if (pageSize) {
              const row = continuous && scroll.current
                ? Math.min(total - 1, Math.max(0, Math.floor(scroll.current.scrollTop / rowHeight))) : offset;
              jump(row - row % pageSize);
            } else {
              setSelection(null);
              clipboard.clear();
            }
            try { localStorage.setItem(preference, value); } catch { /* Keep the current view. */ }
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
            className="ss-input" title="페이지 번호를 입력하고 Enter" ref={pageInput} defaultValue={start / size + 1}
            onKeyDown={(event) => {
              if (event.key !== "Enter" || event.nativeEvent.isComposing || event.keyCode === 229) return;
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
        onPointerDown={(event) => {
          const target = event.target as HTMLElement;
          if (event.button !== 0 || target.closest(".excel-result-resizer")) return;
          const cell = target.closest<HTMLTableCellElement>("[data-row]");
          if (!cell) return;
          event.preventDefault();
          event.currentTarget.focus({ preventScroll: true });
          dragging.current = event.pointerId;
          const focus = { row: Number(cell.dataset.row), column: cell.cellIndex };
          setSelection({ anchor: event.shiftKey && selection ? selection.anchor : focus, focus });
          clipboard.clear();
        }}
        onPointerOver={(event) => {
          if (dragging.current !== event.pointerId) return;
          const cell = (event.target as HTMLElement).closest<HTMLTableCellElement>("[data-row]");
          if (!cell) return;
          const focus = { row: Number(cell.dataset.row), column: cell.cellIndex };
          setSelection(prev => prev && (prev.focus.row !== focus.row || prev.focus.column !== focus.column)
            ? { ...prev, focus } : prev);
        }}
        onKeyDown={(event) => {
          if (event.target !== event.currentTarget) return;
          if (event.key === "Escape") { setSelection(null); clipboard.clear(); }
          if (!event.ctrlKey && !event.metaKey) return;
          if (event.key.toLowerCase() === "a" && complete) {
            event.preventDefault();
            setSelection(full);
            clipboard.clear();
          }
          if (event.key.toLowerCase() === "c" && selection) {
            event.preventDefault();
            void clipboard.copy(tableText(selection), "선택 복사");
          }
        }}
        aria-label="결과 표 스크롤 영역" onScroll={(event) => {
          if (continuous) {
            const row = Math.max(0, Math.floor(event.currentTarget.scrollTop / rowHeight));
            setOffset(Math.min(total - 1, row - row % 4));
          }
        }}>
        <ResultTable result={result} selected={selected}>
          <tbody>
            {continuous && spacer(start)}
            {pages}
            {continuous && spacer(total - end)}
          </tbody>
        </ResultTable>
      </div>
    )}
  </>;
});

const minWidth = 64;
const maxWidth = 2048;

function ResultTable({ result, children, selected }: {
  result: ExcelResult; children: ReactNode; selected: ReturnType<typeof bounds> | null;
}) {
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
            <th key={index} scope="col" data-row={-1}
              data-selected={selected?.top === -1 && index >= selected.left && index <= selected.right || undefined}>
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
