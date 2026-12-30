import { ChevronDown, ChevronRight, FileSpreadsheet, RefreshCw, Sheet, Table2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { ExcelBook, ExcelResultRecord } from "../../api/studio";
import { useStudioDeps } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { InlineError } from "../ui/Feedback";
import { ExcelColumnPicker, excelColumns } from "./ExcelColumnPicker";

// Absence means no access. Only an explicit null selects all columns.
type Picks = Map<string, { columns: string[] | null; catalog_id: string }>;
type Catalog = { id: string; names: string[] };
type HeaderEdit = { mode: string; input: string };
type Header = ExcelResultRecord & HeaderEdit & { automatic: boolean; choices: ReturnType<typeof excelColumns> };
type Headers = Map<string, Header>;
export interface AppliedScope {
  book: ExcelBook;
  id: string;
  picks: Picks;
  headers: Headers;
  resetReference?: number;
}

interface Props {
  visible: boolean;
  locked: boolean;
  applied: AppliedScope | null;
  referencing: boolean;
  onApply: (scope: AppliedScope | null) => void;
  onApplying: (saving: boolean) => void;
}

type Focus = { book: ExcelBook; sheet?: string };
const keyOf = (book: ExcelBook, sheet?: string) => JSON.stringify([book.id, sheet]);
const toggle = (old: Set<string>, key: string) => {
  const next = new Set(old);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  return next;
};

function NodeRow({ name, label, icon, open, checked, partial, disabled, current, onExpand, onFocus, onCheck }: {
  name: string;
  label?: string;
  icon: ReactNode;
  open: boolean;
  checked: boolean;
  partial: boolean;
  disabled: boolean;
  current?: boolean;
  onExpand: () => void;
  onFocus: () => void;
  onCheck: (checked: boolean) => void;
}) {
  return <div className="ss-excel__node" data-current={current}>
    <button type="button" aria-label={name + (open ? " 접기" : " 펼치기")} aria-expanded={open}
      disabled={disabled} onClick={onExpand}>{open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</button>
    <input type="checkbox" aria-label={name} disabled={disabled} checked={checked}
      ref={node => { if (node) node.indeterminate = partial; }}
      onChange={event => onCheck(event.target.checked)} />
    <button type="button" title={name} disabled={disabled} onClick={onFocus}>
      {icon}<span>{label ?? name}</span>
    </button>
  </div>;
}

export function ExcelExplorer({ visible, locked, applied, referencing, onApply, onApplying }: Props) {
  const { api } = useStudioDeps();
  const [books, setBooks] = useState<ExcelBook[]>();
  const [lists, setLists] = useState(new Map<string, Catalog>());
  const [expanded, setExpanded] = useState(new Set<string>());
  const [folded, setFolded] = useState(new Set<string>());
  const [focus, setFocus] = useState<Focus>();
  const [headers, setHeaders] = useState(new Map<string, Headers>());
  const [draftBook, setDraftBook] = useState<ExcelBook>();
  const [picks, setPicks] = useState<Picks>(new Map());
  const [onlyPicked, setOnlyPicked] = useState(false);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [edits, setEdits] = useState(new Map<string, HeaderEdit>());
  const [error, setError] = useState<unknown>();
  const [pending, setPending] = useState("");
  const request = useRef<AbortController | null>(null);
  const disabled = locked || !!pending;
  const activeHeader = focus?.sheet ? headers.get(focus.book.id)?.get(focus.sheet) : undefined;
  const focusKey = focus && keyOf(focus.book, focus.sheet);
  const defaultMode = focus?.sheet ? "auto" : "first";
  const { mode, input } = (focusKey && edits.get(focusKey)) || activeHeader || { mode: defaultMode, input: "" };
  function editHeader(nextMode: string, nextInput: string) {
    if (!focusKey) return;
    const next = new Map(edits);
    if (nextMode === (activeHeader?.mode ?? defaultMode) && nextInput === (activeHeader?.input ?? "")) {
      next.delete(focusKey);
    } else next.set(focusKey, { mode: nextMode, input: nextInput });
    setEdits(next);
  }
  const valid = !["relative", "absolute"].includes(mode) ||
    (/^\d+$/.test(input) && Number(input) >= 1 && Number(input) <= 1_048_576);
  const index = mode === "none" ? 0 : mode === "relative" ? Number(input) : 1;
  const needsHeader = useMemo(() => draftBook &&
    Array.from(picks.keys()).find(name => edits.has(keyOf(draftBook, name))), [picks, edits, draftBook]);
  const selectedHeaders = headers.get(draftBook?.id ?? "");
  const { dirty, whole, count } = useMemo(() => {
    let whole = 0, count = 0;
    let dirty = picks.size !== (applied?.picks.size ?? 0) || (picks.size > 0 && draftBook?.id !== applied?.book.id);
    for (const [sheet, pick] of picks) {
      if (pick.columns === null) whole++;
      else count += pick.columns.length;
      if (dirty) continue;
      const saved = applied?.headers.get(sheet);
      const current = selectedHeaders?.get(sheet);
      const edited = saved ? current?.id !== saved.id : current && !current.automatic;
      dirty = !!edited || JSON.stringify(pick) !== JSON.stringify(applied?.picks.get(sheet));
    }
    return { dirty, whole, count };
  }, [picks, applied, draftBook, selectedHeaders]);

  useEffect(() => {
    if (!visible) return;
    const timer = setTimeout(() => setQuery(search.trim().toLowerCase()), 250);
    return () => clearTimeout(timer);
  }, [search, visible]);

  useEffect(() => () => {
    request.current?.abort();
    request.current = null;
    setPending("");
    onApplying(false);
  }, [visible, onApplying]);

  async function run(label: string, action: (signal: AbortSignal) => Promise<void>) {
    if (request.current || locked || !visible) return;
    const controller = new AbortController();
    request.current = controller;
    setPending(label);
    setError(undefined);
    if (label === "적용" || label === "문서") onApplying(true);
    try {
      await action(controller.signal);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure);
    } finally {
      if (request.current === controller) {
        request.current = null;
        setPending("");
        onApplying(false);
      }
    }
  }

  function selectFocus(book: ExcelBook, sheet?: string) {
    setFocus({ book, sheet });
    setError(undefined);
  }

  function refresh() {
    void run("문서", async signal => {
      const next = await api.listExcelBooks(signal);
      if (signal.aborted) return;
      const byId = new Map(next.map(book => [book.id, book]));
      setBooks(next);
      setLists(new Map());
      setExpanded(new Set());
      setFocus(undefined);
      setHeaders(old => new Map(Array.from(old).filter(([id]) => byId.has(id))));
      if (draftBook) {
        const book = byId.get(draftBook.id);
        setDraftBook(book);
        if (!book) setPicks(new Map());
      }
      if (applied) {
        const book = byId.get(applied.book.id);
        if (!book) onApply(null);
        else if (book.name !== applied.book.name) onApply({ ...applied, book });
      }
    });
  }

  async function sheets(book: ExcelBook, signal: AbortSignal) {
    const known = lists.get(book.id);
    if (known) return known;
    const result = await api.inspectExcelBook(book.id, { signal });
    if (signal.aborted) return;
    const names = result.rows.flatMap(([name]) => typeof name === "string" && name ? [name] : []);
    if (!result.id || result.book_id !== book.id || result.sheet !== null || names.length !== result.total ||
      new Set(names).size !== names.length) throw new Error("시트 목록을 다시 확인하세요.");
    const catalog = { id: result.id, names };
    setLists(old => new Map(old).set(book.id, catalog));
    return catalog;
  }

  function check(book: ExcelBook, sheet: string, columns: string[] | null | undefined) {
    const next: Picks = book.id === draftBook?.id ? new Map(picks) : new Map();
    if (columns === undefined) next.delete(sheet);
    else {
      const catalog_id = next.get(sheet)?.catalog_id ?? lists.get(book.id)?.id;
      if (!catalog_id) return;
      next.set(sheet, { columns, catalog_id });
    }
    setDraftBook(book);
    setPicks(next);
    if (focus?.book.id !== book.id || focus.sheet !== sheet) selectFocus(book, sheet);
    setError(undefined);
  }

  function checkBook(book: ExcelBook, checked: boolean) {
    selectFocus(book);
    if (!checked) {
      setPicks(new Map());
      return;
    }
    void run("시트", async signal => {
      const catalog = await sheets(book, signal);
      if (signal.aborted || !catalog) return;
      const { names } = catalog;
      if (!names.length) throw new Error("보이는 워크시트가 없습니다.");
      const existing = draftBook?.id === book.id ? picks : undefined;
      setDraftBook(book);
      setPicks(new Map(names.map(name => [name, {
        columns: null, catalog_id: existing?.get(name)?.catalog_id ?? catalog.id,
      }])));
    });
  }

  function inspect(book: ExcelBook, sheet?: string, kind: "open" | "capture" | "edit" | "used" = "open") {
    void run("헤더", async signal => {
      const catalog = await sheets(book, signal);
      if (signal.aborted || !catalog) return;
      const { names } = catalog;
      const selectionId = kind === "edit" && activeHeader?.selection ? activeHeader.id : undefined;
      const nextMode = kind === "open" ? "auto" : kind === "capture" && mode === "auto" ? "first" : mode;
      const result = kind === "capture"
        ? await api.inspectExcelSelection(book.id, index, signal)
        : await api.inspectExcelBook(book.id, {
          sheet, signal, selectionId,
          headerIndex: nextMode === "relative" || nextMode === "first" || (selectionId && nextMode === "none")
            ? index : undefined,
          headerRow: nextMode === "absolute" ? Number(input) : !selectionId && nextMode === "none" ? 0 : undefined,
        });
      if (signal.aborted) return;
      const name = result.sheet;
      const choices = excelColumns(result);
      if (result.book_id !== book.id || !result.id || !name || !names.includes(name) ||
        (sheet && name !== sheet) || result.header_row == null ||
        !result.total || choices.length !== result.total ||
        (kind === "capture" && !result.selection) || (selectionId && result.selection !== activeHeader?.selection)) {
        throw new Error("문서와 시트, 선택 범위를 다시 확인하세요.");
      }
      const nextInput = nextMode === "relative" || nextMode === "absolute" ? input : "";
      const header = { ...result, choices, mode: nextMode, input: nextInput, automatic: kind === "open" };
      setHeaders(old => new Map(old).set(book.id, new Map(old.get(book.id)).set(name, header)));
      const key = keyOf(book, name);
      setExpanded(old => new Set(old).add(keyOf(book)).add(key));
      setFolded(old => { const next = new Set(old); next.delete(key); return next; });
      // A different range may give the same letters a new meaning.
      if (kind !== "open" && book.id === draftBook?.id && picks.get(name)?.columns) check(book, name, undefined);
      setFocus({ book, sheet: name });
      if (kind !== "open") setEdits(old => {
        const next = new Map(old);
        next.delete(key);
        if (!focus?.sheet) next.delete(keyOf(book));
        return next;
      });
      if (kind === "capture") {
        setOnlyPicked(false);
        setSearch("");
        setQuery("");
      }
    });
  }

  function cancel() {
    setEdits(new Map());
    setDraftBook(applied?.book);
    setPicks(applied?.picks ?? new Map());
    if (applied) {
      const restored = new Map(applied.headers);
      for (const [name, header] of headers.get(applied.book.id) ?? []) {
        if (header.automatic && !restored.has(name)) restored.set(name, header);
      }
      setHeaders(old => new Map(old).set(applied.book.id, restored));
      setExpanded(old => {
        const next = new Set(old);
        for (const sheet of lists.get(applied.book.id)?.names ?? []) {
          if (!restored.has(sheet)) next.delete(keyOf(applied.book, sheet));
        }
        return next;
      });
    }
    setFocus(undefined);
    setError(undefined);
    setOnlyPicked(false);
  }

  function apply() {
    void run("적용", async signal => {
      if (!draftBook || !picks.size) {
        onApply(null);
        return;
      }
      if (!dirty && applied && referencing) {
        onApply({ ...applied, resetReference: (applied.resetReference ?? 0) + 1 });
        return;
      }
      const entries = Array.from(picks, ([sheet, pick]) => ({
        sheet, ...pick, header_id: selectedHeaders?.get(sheet)?.id ?? null,
      }));
      const result = await api.applyExcelScope(draftBook.id, entries, signal);
      if (signal.aborted) return;
      if (!result.scope_id || result.book_id !== draftBook.id) throw new Error("적용된 문서를 확인하세요.");
      onApply({ id: result.scope_id, book: draftBook, picks, headers: selectedHeaders ?? new Map() });
    });
  }

  function renderBook(book: ExcelBook) {
    const key = keyOf(book);
    const open = expanded.has(key);
    const names = lists.get(book.id)?.names;
    const chosen = draftBook?.id === book.id ? picks : undefined;
    const all = !!names?.length && names.every(name => chosen?.get(name)?.columns === null);
    const matchesBook = book.name.toLowerCase().includes(query);
    const visibleNames = names?.filter(name => (!onlyPicked || chosen?.has(name)) &&
      (matchesBook || name.toLowerCase().includes(query) || matchesColumn(name)));
    function matchesColumn(name: string) {
      const header = headers.get(book.id)?.get(name);
      return header?.choices.some(({ label }) => label.toLowerCase().includes(query));
    }
    if ((onlyPicked && !chosen?.size) || (!matchesBook && !visibleNames?.length)) return null;
    return <li key={book.id}>
      <NodeRow name={book.name} icon={<FileSpreadsheet size={15} />} open={open}
        checked={all} partial={!all && !!chosen?.size} current={focus?.book.id === book.id && !focus.sheet}
        disabled={disabled} onCheck={value => checkBook(book, value)} onFocus={() => selectFocus(book)}
        onExpand={() => {
          selectFocus(book);
          if (open || names) setExpanded(toggle(expanded, key));
          else void run("시트", async signal => {
            await sheets(book, signal);
            if (!signal.aborted) setExpanded(old => new Set(old).add(key));
          });
        }} />
      {open && <ul className="ss-excel__branch">
        {names && !visibleNames?.length && <li>표시할 시트가 없습니다.</li>}
        {visibleNames?.map(name => {
          const id = keyOf(book, name);
          const header = headers.get(book.id)?.get(name);
          const sheetOpen = expanded.has(id);
          const selected = chosen?.get(name)?.columns;
          const props = {
            checked: selected === null, partial: !!selected, disabled,
            onCheck: (value: boolean) => check(book, name, value ? null : undefined),
            onFocus: () => selectFocus(book, name),
          };
          const range = header?.selection ? header.selection + " · Excel 선택 범위" : "시트 사용 범위";
          const top = Number(header?.selection?.match(/\d+/)?.[0]);
          return <li key={name}>
            <NodeRow {...props} name={name} icon={<Sheet size={14} />} open={sheetOpen}
              current={focus?.book.id === book.id && focus.sheet === name}
              onExpand={() => {
                selectFocus(book, name);
                if (sheetOpen || header) setExpanded(toggle(expanded, id));
                else inspect(book, name);
              }} />
            {sheetOpen && header && <div className="ss-excel__branch">
              <NodeRow {...props} name={name + " " + range} label={range} icon={<Table2 size={14} />}
                open={!folded.has(id)} onExpand={() => setFolded(toggle(folded, id))} />
              {!folded.has(id) && <>
                <p className="ss-excel__policy">{header.header_row
                  ? top ? `헤더 ${header.header_row - top + 1}번째 행 (실제 ${header.header_row}행)`
                    : `헤더 ${header.header_row.toLocaleString("ko-KR")}행`
                  : "헤더 없음"} · {selected === null ? header.total : selected?.length ?? 0}/{header.total}열</p>
                <ExcelColumnPicker key={header.id + query} result={header} selected={selected} disabled={disabled}
                  query={matchesBook || name.toLowerCase().includes(query) ? "" : query} onlyPicked={onlyPicked}
                  onChange={cols => check(book, name, cols)} />
              </>}
            </div>}
          </li>;
        })}
      </ul>}
    </li>;
  }

  const nodes = books?.map(renderBook).filter(Boolean);
  return <div className="ss-excel__explorer">
    <p className="ss-excel__policy">자동화와 반출이 허용된 문서만 열어 두세요.</p>
    <Button size="sm" aria-label="열린 통합 문서 새로 고침" icon={<RefreshCw size={14} />}
      disabled={disabled} onClick={refresh}>{books ? "새로 고침" : "열린 문서 찾기"}</Button>
    <input type="search" className="ss-input" placeholder="문서·시트·열 이름 또는 주소"
      aria-label="문서·시트·열 이름 또는 주소 검색" value={search} onChange={e => setSearch(e.target.value)} />
    {search && <p className="ss-excel__policy">불러온 시트와 열만 검색합니다.</p>}
    {picks.size > 0 && books && books.length > 1 &&
      <p className="ss-excel__policy">다른 문서를 선택하면 적용 전 선택만 바뀝니다.</p>}
    <ul className="ss-excel__tree" aria-label="열린 문서와 시트">
      {nodes}
      {nodes && !nodes.length && <li>{!books?.length ? "연결 가능한 통합 문서 없음" : onlyPicked && !picks.size ? "선택한 시트 없음" : "검색 결과 없음"}</li>}
    </ul>
    {pending && <p role="status">{pending === "적용" ? "범위 적용 중…" : `${pending} 불러오는 중…`}</p>}
    {error != null && <InlineError error={error} />}
    {focus && <div className="ss-excel__settings">
      <strong>{focus.book.name}{focus.sheet && " · " + focus.sheet}</strong>
      <label>{focus.sheet ? "헤더 방식" : "Excel 선택 범위 가져오기 전용 헤더"}
        <select className="ss-select" disabled={disabled} value={mode}
          onChange={event => editHeader(event.target.value, "")}>
          {focus.sheet && <option value="auto">자동 감지{activeHeader?.selection && " (시트 사용 범위)"}</option>}
          <option value="first">첫 행</option>
          <option value="relative">N번째 행</option>
          {focus.sheet && !activeHeader?.selection && <option value="absolute">행 번호 지정</option>}
          <option value="none">헤더 없음</option>
        </select>
      </label>
      {(mode === "relative" || mode === "absolute") && <label>
        {mode === "relative" ? "범위 내 행 번호" : "헤더 행 번호"}
        <input className="ss-input" inputMode="numeric" disabled={disabled} value={input}
          aria-invalid={!!input && !valid} onChange={event => editHeader(mode, event.target.value)} />
      </label>}
      {focus.sheet && <div className="ss-excel__controls">
        <Button size="sm" disabled={disabled || !valid || (!!activeHeader?.selection && mode === "auto")}
          onClick={() => inspect(focus.book, focus.sheet, "edit")}>헤더 확인</Button>
        {activeHeader?.selection && <Button size="sm" disabled={disabled || !valid}
          onClick={() => inspect(focus.book, focus.sheet, "used")}>시트 사용 범위로 변경</Button>}
      </div>}
      <Button size="sm" disabled={disabled || !valid || mode === "absolute"}
        onClick={() => inspect(focus.book, undefined, "capture")}>Excel 선택 범위 가져오기</Button>
      <p className="ss-excel__policy">선택 범위는 주소가 고정되며 기본 헤더는 첫 행입니다. 범위·헤더 변경 후 개별 열은 다시 선택하세요.</p>
    </div>}
    <div className="ss-excel__controls">
      <strong>{picks.size ? draftBook?.name + " · " : ""}시트 {picks.size}개 · 전체 열 {whole}곳 · 개별 {count}열</strong>
      <Button size="sm" variant="ghost" onClick={() => setOnlyPicked(!onlyPicked)}>{onlyPicked ? "모두 보기" : "선택만 보기"}</Button>
      <Button size="sm" disabled={disabled || !picks.size} onClick={() => setPicks(new Map())}>선택 해제</Button>
    </div>
    {needsHeader && <p role="status">{needsHeader} 시트에서 변경한 헤더를 먼저 확인하세요.</p>}
    {!dirty && applied && !referencing && <p className="ss-excel__policy">다시 적용하면 대화·결과·변경 권한이 초기화됩니다.</p>}
    {dirty && <p className="ss-excel__policy">{picks.size
      ? "아직 적용되지 않았습니다. 적용하면 대화·결과·변경 권한이 초기화됩니다."
      : "적용하면 조회 대상이 해제되고 대화·결과·변경 권한이 초기화됩니다."}</p>}
    <div className="ss-excel__controls">
      <Button size="sm" disabled={disabled || (!dirty && !needsHeader)} onClick={cancel}>변경 취소</Button>
      <Button size="sm" variant="primary" disabled={disabled || !!needsHeader || (!dirty && !applied)} onClick={apply}>
        {!dirty && applied && !referencing ? "범위 다시 적용" : "범위 적용"}
      </Button>
    </div>
  </div>;
}
