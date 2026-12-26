import { ChartColumn, Columns2 } from "lucide-react";
import { useMemo, useState } from "react";
import type { DbResult } from "../../api/studio";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { compareResults, groupResults, statistics, type Metric } from "./dbResultAnalysis";
import "./DbAnalysis.css";

interface AnalysisProps {
  result: DbResult;
  others: { id: number; label: string; result: DbResult }[];
  active: boolean;
}

export function DbAnalysis({ result, others, active }: AnalysisProps) {
  const [view, setView] = useState<"결과 비교" | "차트·피벗·통계" | null>(null);
  return <>
    <Button size="sm" icon={<Columns2 size={14} aria-hidden />} onClick={() => setView("결과 비교")}>결과 비교</Button>
    <Button size="sm" icon={<ChartColumn size={14} aria-hidden />} disabled={!result.rows.length}
      onClick={() => setView("차트·피벗·통계")}>차트·피벗·통계</Button>
    {active && view && <Dialog title={view} size="lg" onClose={() => setView(null)}>
      <div className="ss-db-analysis">
        {view === "결과 비교" ? <Comparison result={result} others={others} /> : <Visualization result={result} />}
      </div>
    </Dialog>}
  </>;
}

function Truncation() {
  return <p role="status" className="ss-db__warning">행 또는 셀이 잘린 결과입니다. 표시된 데이터만 사용하므로 실제 결과와 다를 수 있습니다.</p>;
}

function cell(value: string | null) {
  return value === null ? <em className="ss-db__null">NULL</em>
    : value.trim() === "" ? <em className="ss-db__null">{JSON.stringify(value)}</em> : value;
}

function Comparison({ result, others }: Pick<AnalysisProps, "result" | "others">) {
  const [id, setId] = useState(others[0]?.id);
  const [keys, setKeys] = useState([0]);
  const base = others.find((other) => other.id === id);
  if (!base) return <p className="ss-db__hint">다른 SQL 탭에서 같은 열을 조회한 뒤 이 탭에서 비교하세요.</p>;
  return <>
    <label className="ss-db__field">기준 탭
      <select className="ss-select" value={id} onChange={(e) => setId(Number(e.target.value))}>
        {others.map((other) => <option value={other.id} key={other.id}>{other.label} · {other.result.rows.length}행</option>)}
      </select>
    </label>
    <p className="ss-db__hint">기준 탭에서 현재 탭({result.rows.length}행)으로 달라진 값을 표시합니다. 공백과 대소문자를 구분합니다.</p>
    {(result.truncated || base.result.truncated) && <Truncation />}
    <div className="ss-db-analysis__keys" role="group" aria-label="비교 키">
      <strong>비교 키</strong>
      {result.columns.map((name, i) => <label key={i}>
        <input type="checkbox" checked={keys.includes(i)} onChange={(e) => {
          setKeys(e.target.checked ? [...keys, i] : keys.filter((k) => k !== i));
        }} />{name}
      </label>)}
    </div>
    <Changes key={JSON.stringify([id, keys])} base={base.result} current={result} keys={keys} />
  </>;
}

function Changes({ base, current, keys }: { base: DbResult; current: DbResult; keys: number[] }) {
  const [page, setPage] = useState(0);
  const changes = useMemo(() => compareResults(base, current, keys), [base, current, keys]);
  if (typeof changes === "string") return <p role="alert" className="ss-db__warning">{changes}</p>;
  if (!changes.length) return <p role="status" className="ss-db__hint">표시된 결과에 차이가 없습니다.</p>;
  const pages = Math.ceil(changes.length / 25);
  return <>
    <div className="ss-db__toolbar-actions">
      {["추가", "삭제", "변경"].map((kind) => <strong key={kind} data-change={kind}>
        {kind} {changes.filter((change) => change.kind === kind).length}행
      </strong>)}
      {pages > 1 && <>
        <Button size="sm" disabled={!page} onClick={() => setPage(page - 1)}>이전</Button>
        {page + 1} / {pages}
        <Button size="sm" disabled={page + 1 === pages} onClick={() => setPage(page + 1)}>다음</Button>
      </>}
    </div>
    <div className="ss-db__result-scroll" tabIndex={0} key={page}>
      <table className="ss-db__result-table" aria-label="달라진 행">
        <thead><tr><th>구분</th>{current.columns.map((name) => <th key={name}>{name}</th>)}</tr></thead>
        <tbody>{changes.slice(page * 25, page * 25 + 25).map((change, i) => <tr key={i}>
          <td data-change={change.kind}>{change.kind}</td>
          {(change.kind === "삭제" ? change.previous : change.current).map((value, col) => (
            change.kind === "변경" && value !== change.previous[col]
              ? <td key={col} className="ss-db-analysis__changed">
                <del>{cell(change.previous[col]!)}</del> → <ins>{cell(value)}</ins>
              </td>
              : <td key={col}>{cell(value)}</td>
          ))}
        </tr>)}</tbody>
      </table>
    </div>
  </>;
}

const format = new Intl.NumberFormat("ko-KR", { maximumSignificantDigits: 15 });
const decimal = (value: number | null) => value === null ? "—" : format.format(value);
const metrics: Metric[] = ["행 수", "합계", "평균", "최솟값", "최댓값"];

function Visualization({ result }: { result: DbResult }) {
  const [mode, setMode] = useState("막대 차트");
  const [group, setGroup] = useState(0);
  const [split, setSplit] = useState(result.columns.length > 1 ? 1 : 0);
  const [metric, setMetric] = useState<Metric>("행 수");
  const [measure, setMeasure] = useState(result.columns.length - 1);
  const pivot = mode === "피벗";
  const stats = mode === "통계";
  function column(label: string, index: number, select: (i: number) => void) {
    return <label className="ss-db__field">{label}
      <select className="ss-select" value={index} onChange={(e) => select(Number(e.target.value))}>
        {result.columns.map((name, i) => <option key={i} value={i}>{i + 1}. {name}</option>)}
      </select>
    </label>;
  }
  return <>
    <div className="ss-db__toolbar-actions">
      {["막대 차트", "피벗", "통계"].map((label) => <Button key={label} size="sm" aria-pressed={mode === label}
        variant={mode === label ? "primary" : "secondary"} onClick={() => setMode(label)}>{label}</Button>)}
      <span className="ss-db__hint">조회 결과 {result.rows.length}행</span>
    </div>
    {result.truncated && <Truncation />}
    {!stats && <div className="ss-db__export-row">
      {column(pivot ? "행 그룹" : "범주", group, setGroup)}
      {pivot && column("열 그룹", split, setSplit)}
      <label className="ss-db__field">집계
        <select className="ss-select" value={metric} onChange={(e) => setMetric(e.target.value as Metric)}>
          {metrics.map((name) => <option key={name}>{name}</option>)}
        </select>
      </label>
      {metric !== "행 수" && column("값", measure, setMeasure)}
    </div>}
    {(stats || metric !== "행 수") && <p className="ss-db__hint">
      숫자 집계는 근삿값입니다. NULL, 숫자가 아닌 값, 유효 숫자 15자리 또는 안전한 숫자 범위를 넘는 값은 제외합니다. 숫자가 없으면 —로 표시합니다.
    </p>}
    {stats ? <Statistics result={result} /> :
      <Groups result={result} group={group} split={pivot ? split : null} metric={metric} measure={measure} />}
  </>;
}

function Statistics({ result }: { result: DbResult }) {
  return <div className="ss-db__result-scroll" tabIndex={0}>
    <table className="ss-db__result-table" aria-label="열별 통계">
      <thead><tr><th>열</th><th>숫자</th><th>NULL</th><th>기타</th><th>합계</th><th>평균</th><th>최솟값</th><th>최댓값</th></tr></thead>
      <tbody>{result.columns.map((name, i) => {
        const stats = statistics(result.rows.map((row) => row[i]!));
        return <tr key={i}>
          <td>{i + 1}. {name}</td><td>{stats.numbers}</td><td>{stats.nulls}</td><td>{stats.excluded}</td>
          <td>{decimal(stats.합계)}</td><td>{decimal(stats.평균)}</td><td>{decimal(stats.최솟값)}</td><td>{decimal(stats.최댓값)}</td>
        </tr>;
      })}</tbody>
    </table>
  </div>;
}

function Groups({ result, group, split, metric, measure }: {
  result: DbResult; group: number; split: number | null; metric: Metric; measure: number;
}) {
  const groups = groupResults(result, group, split, metric, measure);
  if (typeof groups === "string") return <p role="alert" className="ss-db__warning">{groups}</p>;
  const { columns, rows, excluded } = groups;
  const values = rows.map((row) => row.values[0] ?? 0);
  const min = Math.min(0, ...values);
  const range = Math.max(0, ...values) - min || 1;
  const zero = -min / range * 100;
  return <>
    {excluded > 0 && <p role="status" className="ss-db__warning">숫자 집계에서 {excluded}행을 제외했습니다.</p>}
    <div className="ss-db__result-scroll" tabIndex={0}>
      <table className="ss-db__result-table" aria-label={split === null ? "범주별 막대 차트" : "피벗 결과"}>
        <thead><tr><th>{result.columns[group]}</th>
          {split === null ? <><th>{metric}</th><th>분포</th></> :
            columns.map((label, i) => <th key={i}>{cell(label)}</th>)}
        </tr></thead>
        <tbody>{rows.map(({ label, values }, i) => {
          const percentage = (values[0] ?? 0) / range * 100;
          return <tr key={i}>
            <td>{cell(label)}</td>
            {values.map((value, j) => <td key={j}>{decimal(value)}</td>)}
            {split === null && <td className="ss-db-analysis__bars">
              <div aria-hidden>
                <span style={{ left: zero + "%" }} />
                <i data-negative={percentage < 0} style={{ left: zero + Math.min(0, percentage) + "%", width: Math.abs(percentage) + "%" }} />
              </div>
            </td>}
          </tr>;
        })}</tbody>
      </table>
    </div>
  </>;
}
