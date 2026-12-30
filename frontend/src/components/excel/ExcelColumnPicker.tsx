import { Columns3 } from "lucide-react";
import { useMemo, useState } from "react";
import type { ExcelResult } from "../../api/studio";
import { Button } from "../ui/Button";
import { ExcelResults } from "./ExcelResults";

const pageSize = 100;

export function excelColumns(result: ExcelResult) {
  return result.rows.flatMap(([name, address]) => {
    if (typeof address !== "string") return [];
    const label = name ? address + "열 · " + name : address + "열";
    return [{ address, label }];
  });
}

export function ExcelColumnPicker({ result, selected, disabled, query, onlyPicked, onChange }: {
  result: ExcelResult & { choices: ReturnType<typeof excelColumns> };
  selected: string[] | null | undefined;
  disabled: boolean;
  query: string;
  onlyPicked: boolean;
  onChange: (columns: string[] | null | undefined) => void;
}) {
  const [page, setPage] = useState(0);
  const [showTable, setShowTable] = useState(false);
  const columns = result.choices;
  const checked = useMemo(() => new Set(selected === null ? columns.map(c => c.address) : selected), [columns, selected]);
  const matches = useMemo(() => !onlyPicked && !query ? columns :
    columns.filter(c => (!onlyPicked || checked.has(c.address)) && (!query || c.label.toLowerCase().includes(query))),
  [columns, onlyPicked, checked, query]);
  const offset = Math.min(page, Math.max(0, Math.ceil(matches.length / pageSize) - 1)) * pageSize;
  const end = Math.min(offset + pageSize, matches.length);
  function update(next: Set<string>) {
    onChange(!next.size ? undefined : next.size === columns.length ? null :
      columns.filter(c => next.has(c.address)).map(c => c.address));
  }

  return <div className="ss-excel__picker">
    {query && <Button size="sm" disabled={disabled || !matches.length || matches.every(c => checked.has(c.address))}
      onClick={() => update(new Set([...checked, ...matches.map(c => c.address)]))}>검색 결과 선택</Button>}
    <ul className="ss-excel__columns" aria-label={result.sheet + " 열 선택"}>
      {matches.slice(offset, end).map(({ address, label }) => (
        <li key={address}>
          <label title={label}>
            <input type="checkbox" aria-label={label} checked={checked.has(address)} disabled={disabled}
              onChange={event => {
                const next = new Set(checked);
                if (event.target.checked) next.add(address);
                else next.delete(address);
                update(next);
              }} />
            <Columns3 size={13} aria-hidden />
            <span>{label}</span>
          </label>
        </li>
      ))}
    </ul>
    {!matches.length && <p className="ss-excel__policy">표시할 열이 없습니다.</p>}
    {matches.length > pageSize && <div className="ss-excel__controls">
      <Button size="sm" disabled={!offset} onClick={() => setPage(offset / pageSize - 1)}>이전 열</Button>
      <span>{offset + 1}–{end} / {matches.length.toLocaleString("ko-KR")}</span>
      <Button size="sm" disabled={end === matches.length} onClick={() => setPage(offset / pageSize + 1)}>다음 열</Button>
    </div>}
    <details onToggle={event => setShowTable(event.currentTarget.open)}>
      <summary>열 목록 표로 보기</summary>
      {showTable && <ExcelResults result={result} onInsert={() => {}} inserted={false} inserting={false} />}
    </details>
  </div>;
}
