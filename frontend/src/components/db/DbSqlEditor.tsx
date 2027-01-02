import { useCallback, useId, useRef, useState, type Ref } from "react";
import type { DbSource } from "../../api/studio";
import { quoteIdentifier } from "./dbSql";

const keywords = ["SELECT", "FROM", "WHERE", "ORDER BY", "GROUP BY", "HAVING", "DISTINCT", "JOIN", "LEFT JOIN",
  "INNER JOIN", "ON", "AS", "AND", "OR", "IS NULL", "IS NOT NULL", "BETWEEN", "LIKE", "IN", "ASC", "DESC",
  "COUNT", "SUM", "AVG", "MIN", "MAX", "CASE", "WHEN", "THEN", "ELSE", "END"];

export function useDbNames() {
  const names = useRef({ tables: [] as string[], columns: [] as string[] });
  const add = useCallback((tables: string[], columns: string[]) => {
    const merge = (fresh: string[], old: string[]) => Array.from(new Set([...fresh, ...old])).slice(0, 2000);
    names.current = { tables: merge(tables, names.current.tables), columns: merge(columns, names.current.columns) };
  }, []);
  return { names, add };
}

interface Option { label: string; value: string; kind: string }
interface Suggestions { sql: string; start: number; end: number; options: Option[]; index: number }

export function DbSqlEditor({ editor, sql, hidden, locked, engine, scoped, names, onEdit, onReview }: {
  editor: Ref<HTMLTextAreaElement>;
  sql: string;
  hidden: boolean;
  locked: boolean;
  engine: DbSource["engine"];
  scoped?: boolean;
  names: ReturnType<typeof useDbNames>["names"];
  onEdit: (sql: string) => void;
  onReview: () => void;
}) {
  const id = useId();
  const area = useRef<HTMLTextAreaElement | null>(null);
  const [menu, setMenu] = useState<Suggestions | null>(null);
  const open = !hidden && !locked && menu?.sql === sql ? menu : null;
  if (menu && !open) setMenu(null);

  function suggest(target: HTMLTextAreaElement, explicit = false) {
    setMenu(null);
    const end = target.selectionStart;
    const before = target.value.slice(0, end);
    if (end !== target.selectionEnd || /^[\p{L}\d_$#]/u.test(target.value.slice(end)) ||
        /['"`]/.test(before.replace(/'(?:''|[^'])*'|"(?:[^"]|"")*"|`(?:``|[^`])*`/g, ""))) return;
    const word = /[\p{L}\d_$#]+$/u.exec(before)?.[0] ?? "";
    const start = end - word.length;
    if ((!explicit && word.length < 2) || before[start - 1] === ":") return;
    const options: Option[] = [];
    const prefix = word.toUpperCase();
    function add(list: string[], kind: string) {
      for (const label of list) {
        if (options.length >= 8) break;
        if (!label.toUpperCase().startsWith(prefix)) continue;
        const value = kind === "키워드" ? label : quoteIdentifier(engine, label, kind === "테이블" && scoped && !owner);
        if (value !== word && target.value.length - word.length + value.length <= 16000) options.push({ label, value, kind });
      }
    }
    const context = before.slice(0, start);
    const table = /\b(?:FROM|JOIN)\s+$/i.test(context);
    const owner = scoped && /\b(?:FROM|JOIN)\s+("(?:[^"]|"")+"|[\p{L}\d_$#]+)\s*\.\s*$/iu.exec(context)?.[1];
    if (table) add(names.current.tables, "테이블");
    if (owner) {
      const prefix = (owner.startsWith('"') ? owner.slice(1, -1).replaceAll('""', '"') : owner.toUpperCase()) + ".";
      add(names.current.tables.filter((name) => name.startsWith(prefix))
        .map((name) => name.slice(prefix.length)), "테이블");
    } else if (before[start - 1] === ".") add(names.current.columns, "열");
    else {
      add([...keywords, engine === "mysql" ? "LIMIT" : "FETCH FIRST"], "키워드");
      if (!table) add(names.current.tables, "테이블");
      add(names.current.columns, "열");
    }
    area.current = target;
    if (options.length) setMenu({ sql: target.value, start, end, options, index: 0 });
  }

  function insert(option: Option) {
    if (!open || !area.current) return;
    const target = area.current;
    target.setRangeText(option.value, open.start, open.end, "end");
    onEdit(target.value);
    setMenu(null);
    target.focus();
  }

  return <div hidden={hidden} className="ss-db-sql">
    <textarea ref={editor} hidden={hidden} aria-label="SQL" className="ss-textarea ss-db__sql" spellCheck={false}
      maxLength={16000} value={sql} readOnly={locked || hidden} autoComplete="off"
      aria-keyshortcuts="Control+Space Control+Enter Meta+Enter"
      aria-autocomplete="list" aria-controls={open ? id : undefined}
      aria-activedescendant={open ? id + open.index : undefined}
      placeholder="SELECT … WHERE serial = :serial" title="자동 완성 Ctrl+Space · 파라미터 :name"
      onBlur={() => setMenu(null)} onClick={() => setMenu(null)}
      onChange={(event) => {
        onEdit(event.target.value);
        if (!(event.nativeEvent as InputEvent).isComposing) suggest(event.target);
        else setMenu(null);
      }}
      onKeyDown={(event) => {
        if (locked || hidden || event.nativeEvent.isComposing || event.keyCode === 229) return;
        if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
          event.preventDefault();
          setMenu(null);
          if (!event.repeat) onReview();
        } else if (event.ctrlKey && event.key === " ") {
          event.preventDefault();
          suggest(event.currentTarget, true);
        } else if (open && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
          event.preventDefault();
          const n = open.options.length;
          setMenu({ ...open, index: (open.index + (event.key === "ArrowDown" ? 1 : -1) + n) % n });
        } else if (open && !event.shiftKey && !event.altKey && !event.ctrlKey && !event.metaKey &&
          (event.key === "Tab" || event.key === "Enter")) {
          event.preventDefault();
          insert(open.options[open.index]!);
        } else if (open) setMenu(null);
      }} />
    {open && <div role="listbox" id={id} aria-label="SQL 자동 완성" className="ss-db-sql__options">
      {open.options.map((option, i) => <button type="button" tabIndex={-1} role="option" id={id + i}
        key={i} aria-selected={open.index === i} onMouseDown={(e) => e.preventDefault()} onClick={() => insert(option)}>
        <span>{option.label}</span><small>{option.kind}</small>
      </button>)}
    </div>}
  </div>;
}
