import { ClipboardCheck, ClipboardCopy } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { ExcelResult } from "../../api/studio";
import { Button } from "../ui/Button";

export type LoadPage = (id: string, offset: number, limit: number, signal: AbortSignal) => Promise<ExcelResult>;
export type Row = ExcelResult["rows"][number];
export interface CellPosition { row: number; column: number }
export interface Selection { anchor: CellPosition; focus: CellPosition }
type Progress = (done: number, total: number) => void;
export type BuildText = (signal: AbortSignal, progress: Progress) => Promise<string>;

export function bounds({ anchor, focus }: Selection) {
  return {
    top: Math.min(anchor.row, focus.row), bottom: Math.max(anchor.row, focus.row),
    left: Math.min(anchor.column, focus.column), right: Math.max(anchor.column, focus.column),
  };
}

export async function readPage(result: ExcelResult, loadPage: LoadPage | undefined,
  offset: number, size: number, signal: AbortSignal) {
  const length = Math.min(size, result.total - offset);
  if (offset + length <= result.rows.length) return result.rows.slice(offset, offset + length);
  if (!loadPage || !result.page_size) throw new Error("전체 결과를 가져올 수 없습니다. 다시 조회하세요.");
  const next = await loadPage(result.id, offset, size, signal);
  if (next.id !== result.id || next.book_id !== result.book_id || next.offset !== offset ||
      next.total !== result.total || next.rows.length !== length ||
      next.rows.some(row => row.length !== result.columns.length)) {
    throw new Error("조회 결과가 일치하지 않습니다. 다시 조회하세요.");
  }
  return next.rows;
}

export async function collectRows(result: ExcelResult, loadPage: LoadPage | undefined, signal: AbortSignal,
  start: number, end: number, format: (row: Row, index: number) => string, separator: string, progress: Progress) {
  const parts: string[] = [];
  const size = result.page_size || 500;
  for (let offset = start; offset < end; offset += size) {
    signal.throwIfAborted();
    const rows = await readPage(result, loadPage, offset, Math.min(size, end - offset), signal);
    signal.throwIfAborted();
    parts.push(rows.map((row, i) => format(row, offset + i)).join(separator));
    if (offset + size < end) progress(offset + size - start, end - start);
  }
  return parts.join(separator);
}

function tsv(value: Row[number]) {
  if (typeof value !== "string") return value == null ? "" : String(value);
  const text = /^\s*[=+@-]/.test(value) ? "'" + value : value;
  return /[\t\r\n"]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
}

export async function copyTableText(result: ExcelResult, loadPage: LoadPage | undefined,
  signal: AbortSignal, selection: Selection, progress: Progress) {
  const { top, bottom, left, right } = bounds(selection);
  const line = (row: Row) => row.slice(left, right + 1).map(tsv).join("\t");
  const body = await collectRows(result, loadPage, signal, Math.max(top, 0), bottom + 1, line, "\r\n", progress);
  if (top >= 0) return body;
  const header = line(result.columns.map((name, i) => name || result.column_addresses?.[i] || ""));
  return bottom >= 0 ? header + "\r\n" + body : header;
}

// Hidden result tabs stay mounted. Coordinate them against the same system clipboard.
let latestCopy: AbortController | null = null;
let pendingWrite: Promise<void> = Promise.resolve();

export function useExcelCopy() {
  const current = useRef<AbortController | null>(null);
  const [phase, setPhase] = useState<"idle" | "preparing" | "writing">("idle");
  const [message, setMessage] = useState("");
  const [error, setError] = useState(false);
  const [completed, setCompleted] = useState("");
  useEffect(() => () => {
    const controller = current.current;
    current.current = null;
    controller?.abort();
  }, []);
  useEffect(() => {
    if (!completed) return;
    const timer = window.setTimeout(() => {
      setCompleted("");
      setMessage("");
    }, 2000);
    return () => window.clearTimeout(timer);
  }, [completed]);

  async function copy(build: BuildText, label: string) {
    const controller = new AbortController();
    latestCopy?.abort();
    latestCopy = controller;
    current.current = controller;
    controller.signal.addEventListener("abort", () => {
      if (latestCopy === controller) latestCopy = null;
      if (current.current !== controller) return;
      current.current = null;
      setMessage("복사 취소됨");
      setPhase("idle");
    }, { once: true });
    setCompleted("");
    setPhase("preparing");
    setMessage("복사 중…");
    setError(false);
    try {
      const text = await build(controller.signal, (done, total) => {
        if (current.current !== controller || controller.signal.aborted) return;
        setMessage(`복사 준비 중 · ${done.toLocaleString("ko-KR")} / ${total.toLocaleString("ko-KR")}행`);
      });
      await pendingWrite;
      controller.signal.throwIfAborted();
      // A clipboard write cannot be revoked. Subsequent requests wait for its outcome.
      latestCopy = null;
      setPhase("writing");
      const write = navigator.clipboard.writeText(text);
      pendingWrite = write.catch(() => undefined);
      await write;
      if (current.current !== controller) return;
      setCompleted(label);
      setMessage(label + " 완료");
    } catch (failure) {
      if (current.current !== controller) return;
      setError(true);
      setMessage(failure instanceof Error && !(failure instanceof DOMException) && !(failure instanceof TypeError)
        ? failure.message : "복사하지 못했습니다. 클립보드 권한을 확인하세요.");
    } finally {
      if (latestCopy === controller) latestCopy = null;
      if (current.current === controller) {
        current.current = null;
        setPhase("idle");
      }
    }
  }
  function clear() {
    if (phase !== "idle") return;
    setCompleted("");
    setMessage("");
    setError(false);
  }
  return {
    copy, busy: phase !== "idle", message, error, clear, completed,
    cancel: phase === "preparing" ? () => current.current?.abort() : undefined,
  };
}

export function ExcelCopyButton({ clipboard, label, build }: {
  clipboard: ReturnType<typeof useExcelCopy>;
  label: string;
  build: BuildText | null;
}) {
  const Icon = clipboard.completed === label ? ClipboardCheck : ClipboardCopy;
  return <Button size="sm" icon={<Icon size={15} aria-hidden />} disabled={!build || clipboard.busy}
    onClick={() => { if (build) void clipboard.copy(build, label); }}>{label}</Button>;
}
