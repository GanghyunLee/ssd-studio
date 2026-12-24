import { useId, useRef, useState } from "react";
import type { KeyboardEvent, ReactNode } from "react";
import type { ExcelResult } from "../../api/studio";
import "./ExcelResults.css";

type View = "table" | "chart";

export type { ExcelResult } from "../../api/studio";

interface Props {
  result: ExcelResult | null;
  onInsert: () => void;
  inserting: boolean;
  inserted: boolean;
  undone?: boolean;
  disabled?: boolean;
}

interface Point {
  label: string;
  value: number;
}

const count = new Intl.NumberFormat("ko-KR");
const axisNumber = new Intl.NumberFormat("ko-KR", { notation: "compact", maximumSignificantDigits: 3 });
const chartLimit = 100;

function getChartPoints(result: ExcelResult): Point[] | null {
  if (!result.chart || result.columns.length !== 2 || result.rows.length === 0) return null;

  const points: Point[] = [];
  for (const [label, value] of result.rows) {
    if (typeof value !== "number" || !Number.isFinite(value)) return null;
    points.push({ label: label == null || label === "" ? "(빈 값)" : String(label), value });
  }
  return points;
}

function Chart({ kind, columns, points }: {
  kind: NonNullable<ExcelResult["chart"]>;
  columns: string[];
  points: Point[];
}) {
  const shown = points.slice(0, chartLimit);
  const width = Math.max(480, shown.length * 38 + 90);
  const height = 258;
  const left = 68;
  const top = 18;
  const bottom = 214;
  const right = width - 20;
  const step = (right - left) / shown.length;
  const barWidth = Math.min(step * 0.62, 38);
  const values = shown.map(({ value }) => value);
  const min = Math.min(0, ...values);
  const max = Math.max(0, ...values);
  const scale = Math.max(-min, max) || 1;
  const low = min / scale;
  const high = max / scale || (min === max ? 1 : 0);
  const y = (value: number) => bottom - ((value / scale - low) / (high - low)) * (bottom - top);
  const x = (index: number) => left + step * (index + 0.5);
  const zero = y(0);
  const ticks = new Set([low, low * 0.75 + high * 0.25, (low + high) / 2, low * 0.25 + high * 0.75, high]);

  return (
    <figure className="excel-result-chart">
      <figcaption>
        {columns[1]} · {columns[0]}별 {kind === "bar" ? "막대 차트" : "선 차트"}
        {points.length > shown.length && <span>처음 {count.format(shown.length)}개 표시 · 제공된 값 {count.format(points.length)}개</span>}
      </figcaption>
      <div className="excel-result-scroll" role="region" tabIndex={0} aria-label="차트 스크롤 영역">
        <svg viewBox={`0 0 ${width} ${height}`} role="img"
          aria-label={`${columns[0]}별 ${columns[1]} ${kind === "bar" ? "막대 차트" : "선 차트"}`}
          style={{ minWidth: width }}>
          {Array.from(ticks, (tick) => {
            const value = tick * scale;
            const position = y(value);
            return (
              <g key={tick}>
                <line className="excel-result-gridline" x1={left} x2={right} y1={position} y2={position} />
                <text x={left - 8} y={position} textAnchor="end" dominantBaseline="middle">
                  {axisNumber.format(value)}
                </text>
              </g>
            );
          })}
          <line className="excel-result-zero" x1={left} x2={right} y1={zero} y2={zero} />
          {kind === "line" && (
            <polyline className="excel-result-line" points={shown.map(({ value }, index) => `${x(index)},${y(value)}`).join(" ")} />
          )}
          {shown.map(({ label, value }, index) => {
            const position = y(value);
            const center = x(index);
            const labelLength = Math.max(2, Math.floor(step / 12));
            const characters = Array.from(label);
            const shortLabel = characters.length > labelLength
              ? `${characters.slice(0, labelLength - 1).join("")}…` : label;
            return (
              <g key={index} className="excel-result-point" data-negative={value < 0}>
                <title>{label} · {value}</title>
                {kind === "bar" && value !== 0 ? (
                  <rect x={center - barWidth / 2} y={Math.min(zero, position)}
                    width={barWidth} height={Math.abs(zero - position)} rx={2} />
                ) : (
                  <circle cx={center} cy={position} r={kind === "line" ? 4 : 2} />
                )}
                <text x={center} y={height - 19} textAnchor="middle">{shortLabel}</text>
              </g>
            );
          })}
        </svg>
      </div>
    </figure>
  );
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

function ResultView({ result, onInsert, inserting, inserted, undone, disabled }: Omit<Props, "result"> & { result: ExcelResult }) {
  const id = useId();
  const points = getChartPoints(result);
  const chartLabels = points ? result.columns.map((name, index) => {
    const address = result.column_addresses?.[index];
    if (!name) return address ? `${address}열` : "이름 없음";
    return address && result.columns[0] === result.columns[1] ? `${name}(${address}열)` : name;
  }) : [];
  const [tab, setTab] = useState<View>(points ? "chart" : "table");
  const view = points ? tab : "table";
  const total = count.format(result.total);
  const header = result.header_row == null ? null
    : result.header_row === 0 ? "헤더 없음" : `헤더 ${count.format(result.header_row)}행`;
  const tableLimit = Math.max(1, Math.min(1000, Math.floor(20_000 / Math.max(1, result.columns.length))));
  const rows = result.rows.slice(0, tableLimit);
  const tabs: View[] = points ? ["table", "chart"] : ["table"];

  function moveTab(event: KeyboardEvent<HTMLButtonElement>) {
    if (tabs.length < 2) return;
    let next: View;
    switch (event.key) {
      case "Home": next = "table"; break;
      case "End": next = "chart"; break;
      case "ArrowLeft":
      case "ArrowRight": next = view === "table" ? "chart" : "table"; break;
      default: return;
    }
    event.preventDefault();
    setTab(next);
    event.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`[data-view="${next}"]`)?.focus();
  }

  return (
    <section className="excel-results" aria-label="Excel 결과">
      <header className="excel-results-header">
        <div className="excel-results-summary">
          <strong>{result.sheet || "조회 결과"}</strong>
          <span>전체 {total}행</span>
          {header && <span>{header}</span>}
        </div>
        {points && (
          <button type="button" className="excel-result-insert" onClick={onInsert} disabled={disabled || inserting || inserted || undone}>
            {undone ? "되돌리기 완료" : inserted ? "Excel에 삽입됨" : inserting ? "삽입 중…" : "Excel에 차트 삽입"}
          </button>
        )}
      </header>
      <div className="excel-result-tabs" role="tablist" aria-label="결과 보기">
        {tabs.map((name) => (
          <button key={name} type="button" id={`${id}-${name}-tab`} role="tab" data-view={name}
            aria-controls={`${id}-${name}`} aria-selected={view === name} tabIndex={view === name ? 0 : -1}
            onKeyDown={moveTab} onClick={() => setTab(name)}>
            {name === "table" ? "표" : "차트"}
          </button>
        ))}
      </div>
      <div id={`${id}-table`} role="tabpanel" aria-labelledby={`${id}-table-tab`} hidden={view !== "table"}>
        {rows.length < result.total && (
          <p className="excel-result-note">전체 {total}행 중 처음 {count.format(rows.length)}행 표시</p>
        )}
        {rows.length === 0 && <p className="excel-result-note">표시할 행이 없습니다.</p>}
        {result.columns.length > 0 && (
          <div className="excel-result-scroll excel-result-table" role="region" tabIndex={0} aria-label="결과 표 스크롤 영역">
            <ResultTable result={result}>
              <tbody>
                {rows.map((row, index) => (
                  <tr key={index}>
                    {result.columns.map((_, column) => {
                      const value = row[column];
                      return <td key={column} className={typeof value === "number" ? "excel-result-number" : undefined}>
                        {value == null ? "" : String(value)}
                      </td>;
                    })}
                  </tr>
                ))}
              </tbody>
            </ResultTable>
          </div>
        )}
      </div>
      {result.chart && points && (
        <div id={`${id}-chart`} role="tabpanel" aria-labelledby={`${id}-chart-tab`} hidden={view !== "chart"}>
          <Chart kind={result.chart} columns={chartLabels} points={points} />
        </div>
      )}
    </section>
  );
}

export function ExcelResults({ result, ...actions }: Props) {
  return result ? <ResultView key={JSON.stringify([result.book_id, result.id])} result={result} {...actions} /> : null;
}
