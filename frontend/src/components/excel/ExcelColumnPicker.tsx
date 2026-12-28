import { useMemo, useState } from "react";
import type { ExcelResult } from "../../api/studio";
import { Button } from "../ui/Button";
import { ExcelResults } from "./ExcelResults";
import type { SelectedHeader } from "./ExcelWorkspace";

const pageSize = 100;
const maxColumns = 1000;

export function ExcelColumnPicker({ result, selectedHeader, busy, referencing, onSelectHeader }: {
  result: ExcelResult;
  selectedHeader: SelectedHeader | null;
  busy: boolean;
  referencing: boolean;
  onSelectHeader: (header: SelectedHeader) => void;
}) {
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [showTable, setShowTable] = useState(false);
  const [checked, setChecked] = useState(() => new Set<string>());
  const columns = useMemo(() => result.rows.flatMap(([name, address]) =>
    typeof address === "string" ? [{ address, name: typeof name === "string" ? name : "" }] : []
  ), [result]);
  const matches = useMemo(() => {
    const query = search.trim().toLowerCase();
    return query ? columns.filter(({ name, address }) =>
      name.toLowerCase().includes(query) || (address + "열").toLowerCase().includes(query)) : columns;
  }, [columns, search]);
  const { sheet, header_row: row } = result;
  if (!sheet || row == null) return null;
  const active = selectedHeader?.id === result.id ? selectedHeader : null;
  const same = active && (active.addresses?.length ?? 0) === checked.size &&
    (!active.addresses || active.addresses.every(address => checked.has(address)));
  const end = Math.min(offset + pageSize, matches.length);
  const allMatches = new Set(checked);
  if (matches.length <= maxColumns) for (const col of matches) allMatches.add(col.address);
  const tooMany = matches.length > maxColumns || allMatches.size > maxColumns;
  const allColumns = result.selection ? "범위 안의 모든 열" : "시트의 모든 열";
  const applyLabel = checked.size ? `선택한 ${checked.size}개 열 사용`
    : result.selection ? "이 범위 사용" : "이 헤더 사용";

  const apply = () => {
    const addresses = columns.filter(col => checked.has(col.address)).map(col => col.address);
    onSelectHeader({
      id: result.id, bookId: result.book_id, sheet, row,
      ...(result.selection && { selection: result.selection }),
      ...(addresses.length && { addresses }),
    });
  };

  return <div className="ss-excel__picker">
    <div className="ss-excel__controls">
      <input className="ss-input" type="search" placeholder="열 이름 또는 주소 검색" aria-label="열 이름 또는 주소 검색"
        value={search} onChange={event => { setSearch(event.target.value); setOffset(0); }} />
      <Button size="sm" disabled={busy || tooMany || !matches.length || allMatches.size === checked.size}
        onClick={() => setChecked(allMatches)}>{search.trim() ? "검색 결과 선택" : "전체 선택"}</Button>
      <Button size="sm" disabled={busy || !checked.size} onClick={() => setChecked(new Set())}>체크 해제</Button>
      <span className="ss-excel__policy">{row ? "헤더 " + row.toLocaleString("ko-KR") + "행" : "헤더 없음"} · {columns.length.toLocaleString("ko-KR")}개 열</span>
    </div>
    <ul className="ss-excel__columns" key={offset + ":" + search} aria-label={sheet + " 열 선택"}>
      {matches.slice(offset, end).map(({ name, address }) => (
        <li key={address}>
          <label title={name ? address + "열 · " + name : address + "열"}>
            <input type="checkbox" aria-label={name ? address + "열 · " + name : address + "열"}
              checked={checked.has(address)}
              disabled={busy || (!checked.has(address) && checked.size >= maxColumns)}
              onChange={event => {
                const next = new Set(checked);
                if (event.target.checked) next.add(address);
                else next.delete(address);
                setChecked(next);
              }} />
            <strong>{address}열</strong>{name && <span> · {name}</span>}
          </label>
        </li>
      ))}
    </ul>
    {!matches.length && <p className="ss-excel__policy">검색한 열이 없습니다.</p>}
    {matches.length > pageSize && <div className="ss-excel__controls">
      <Button size="sm" disabled={!offset} onClick={() => setOffset(offset - pageSize)}>이전 열</Button>
      <span>{offset + 1}–{end} / {matches.length.toLocaleString("ko-KR")}</span>
      <Button size="sm" disabled={end === matches.length} onClick={() => setOffset(end)}>다음 열</Button>
    </div>}
    <div className="ss-excel__controls">
      <Button size="sm" variant="primary" disabled={busy || (!!same && !referencing)} onClick={apply}>
        {applyLabel}
      </Button>
      <span className="ss-excel__policy">
        {referencing ? "이전 표를 참조 중입니다. 원본 범위를 적용하면 이전 표 참조가 꺼집니다."
          : same ? (checked.size ? "적용됨 · 선택한 열만 조회합니다." : `적용됨 · ${allColumns}을 사용합니다.`)
          : checked.size ? "아직 적용되지 않았습니다. 선택한 열 사용 버튼을 누르세요."
            : `체크한 열이 없으면 ${allColumns}을 사용합니다.`}
        {tooMany && " 최대 1,000개까지 선택할 수 있습니다."}
      </span>
    </div>
    <details onToggle={event => setShowTable(event.currentTarget.open)}>
      <summary>열 목록 표로 보기</summary>
      {showTable && <ExcelResults result={result} onInsert={() => {}} inserted={false} inserting={false} />}
    </details>
  </div>;
}
