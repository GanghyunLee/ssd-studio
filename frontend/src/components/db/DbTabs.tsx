import { Copy, Plus, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import type { DbDraft, DbResult, DbTabSnapshot } from "../../api/studio";
import { Button, IconButton } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import type { DbParametersMap } from "./DbParameters";

const MAX_TABS = 8;

// A query returns a new immutable grid. Reuse its size until the tab releases it.
const sizes = new WeakMap<DbResult, { units: number; cells: number }>();

function resultSize(result: DbResult) {
  const cached = sizes.get(result);
  if (cached) return cached;
  let units = 0;
  let cells = 0;
  for (const grid of [result, result.plan]) {
    if (!grid) continue;
    for (const column of grid.columns) units += column.length;
    for (const row of grid.rows) {
      cells += row.length;
      for (const cell of row) units += cell?.length ?? 0;
    }
  }
  const size = { units, cells };
  sizes.set(result, size);
  return size;
}

export function fitsResultBudget(results: DbResult[]) {
  let units = 0;
  let cells = 0;
  for (const result of results) {
    const size = resultSize(result);
    units += size.units;
    cells += size.cells;
    if (cells > 1_200_000 || units > 20_000_000) return false;
  }
  return true;
}

interface QueryTab {
  id: number;
  sql: string;
  values: DbParametersMap;
  draft: DbDraft | null;
  error: unknown;
  result: {
    draftId: string;
    data: DbResult;
    table?: string;
    executedSql: string;
    edited: boolean;
    elapsed: number;
    previous?: boolean;
  } | null;
}

function newTab(id: number, sql = "", draft: DbDraft | null = null, values = draft?.parameters ?? {}): QueryTab {
  return { id, sql, draft, values, error: null, result: null };
}

export function useDbTabs(initial?: DbTabSnapshot) {
  const nextId = useRef((initial?.sql.length ?? 1) + 1);
  const editor = useRef<HTMLTextAreaElement>(null);
  const focusEditor = useRef(false);
  const [tabs, setTabs] = useState(() => initial?.sql.map((sql, i) => newTab(i + 1, sql)) ?? [newTab(1)]);
  const [selected, select] = useState((initial?.selected ?? 0) + 1);
  const [pending, setPending] = useState<Pick<QueryTab, "sql" | "values"> | null>(null);
  const tab = tabs.find((item) => item.id === selected)!;

  useLayoutEffect(() => {
    if (focusEditor.current) editor.current?.focus();
    focusEditor.current = false;
  }, [selected]);

  // An async response belongs to the original tab, even after a re-render.
  function update(patch: Partial<Omit<QueryTab, "id">>) {
    setTabs((current) => current.map((item) => item.id === selected ? { ...item, ...patch } : item));
  }

  function open(sql = "", draft: DbDraft | null = null) {
    if (tabs.length >= MAX_TABS) {
      if (draft) {
        setPending({ sql, values: draft.parameters ?? {} });
        return false;
      }
      update({ error: new Error(`SQL 탭은 최대 ${MAX_TABS}개입니다. 다른 탭을 닫고 다시 시도하세요.`) });
      return false;
    }
    const added = newTab(nextId.current++, sql, draft);
    setTabs((current) => [...current, added]);
    select(added.id);
    return true;
  }

  function close(id: number) {
    const index = tabs.findIndex((item) => item.id === id);
    const remaining = tabs.filter((item) => item.id !== id);
    if (!remaining.length) remaining.push(newTab(nextId.current++));
    if (selected === id) select((remaining[index] ?? remaining.at(-1)!).id);
    setTabs(remaining);
  }

  function openPending() {
    if (!pending || tabs.length >= MAX_TABS) return;
    const added = newTab(nextId.current++, pending.sql, null, pending.values);
    setTabs((current) => [...current, added]);
    select(added.id);
    setPending(null);
  }

  return { tabs, tab, editor, focusEditor, open, close, select, update, pending, openPending };
}

export function DbTabs({ model, locked, active }: {
  model: ReturnType<typeof useDbTabs>;
  locked: boolean;
  active: boolean;
}) {
  const { tabs, tab, open, close, select, pending, openPending } = model;
  const [closing, setClosing] = useState<number | null>(null);
  const current = useRef<HTMLButtonElement>(null);
  const focusAfterChange = useRef(false);

  useLayoutEffect(() => {
    if (active && focusAfterChange.current) current.current?.focus();
    focusAfterChange.current = false;
  }, [active, tabs, tab.id]);

  function add(sql?: string) {
    if (open(sql)) model.focusEditor.current = true;
  }

  function remove(id: number) {
    close(id);
    focusAfterChange.current = true;
  }

  function requestClose(item: QueryTab) {
    if (item.sql.trim() || item.result) setClosing(item.id);
    else remove(item.id);
  }

  function navigate(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    if (event.nativeEvent.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    let next: number;
    switch (event.key) {
      case "ArrowLeft": next = (index + tabs.length - 1) % tabs.length; break;
      case "ArrowRight": next = (index + 1) % tabs.length; break;
      case "Home": next = 0; break;
      case "End": next = tabs.length - 1; break;
      case "Delete":
        event.preventDefault();
        if (!event.repeat) requestClose(tabs[index]!);
        return;
      default: return;
    }
    event.preventDefault();
    if (tabs[next] !== tab) {
      select(tabs[next]!.id);
      focusAfterChange.current = true;
    } else current.current?.focus();
  }

  useEffect(() => {
    if (active) current.current?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [tab.id, active]);

  return <>
    {pending && <div className="ss-db__toolbar-actions">
      <span className="ss-db__hint" role="status">
        최근 에이전트 초안이 대기 중입니다.{tabs.length >= MAX_TABS && " 탭을 하나 닫아 주세요."}
      </span>
      <Button size="sm" disabled={locked || tabs.length >= MAX_TABS} onClick={openPending}>대기 초안 열기</Button>
    </div>}
    <div className="ss-db-tabs">
      <div className="ss-db-tabs__list" role="group" aria-label="SQL 탭">
        {tabs.map((item, index) => <div key={item.id} className="ss-db-tabs__item" data-selected={tab.id === item.id}>
          <button type="button" aria-pressed={tab.id === item.id} disabled={locked}
            ref={tab.id === item.id ? current : null} onClick={() => select(item.id)} onKeyDown={(event) => navigate(event, index)}
            title={item.sql.slice(0, 160) || "빈 SQL 탭"}>
            SQL {item.id}
            {item.result && <span>{item.result.data.rows.length.toLocaleString("ko-KR")}행</span>}
          </button>
          <IconButton size="sm" disabled={locked} label={`SQL ${item.id} 닫기`} icon={<X size={13} aria-hidden />}
            onClick={() => requestClose(item)} />
        </div>)}
      </div>
      <IconButton label="새 SQL 탭" disabled={locked} icon={<Plus size={16} aria-hidden />} onClick={() => add()} />
      <IconButton label="SQL 복제" title="SQL만 새 탭으로 복제" disabled={locked || !tab.sql.trim()}
        icon={<Copy size={15} aria-hidden />} onClick={() => add(tab.sql)} />
      {active && closing !== null && <ConfirmDialog title={`SQL ${closing} 닫기`} tone="danger"
        message="이 탭의 SQL과 입력값, 조회 결과를 지울까요? 저장한 즐겨찾기는 유지됩니다."
        confirmLabel="탭 닫기" onConfirm={() => { if (!locked) remove(closing); }} onClose={() => setClosing(null)} />}
    </div>
  </>;
}
