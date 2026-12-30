import { Markdown } from "@agent-loom/chat-ui";
import { memo, useMemo, useState } from "react";
import type { ExcelResult } from "../../api/studio";
import { useResource } from "../../state/useResource";
import { InlineError } from "../ui/Feedback";
import { collectRows, ExcelCopyButton, readPage, useExcelCopy, type LoadPage, type Row } from "./excelCopy";

const count = new Intl.NumberFormat("ko-KR");

// Treat workbook text as data even when it contains Markdown links, images or headings.
function literal(value: Row[number]) {
  if (value == null || value === "") return "빈 값";
  return String(value).replace(/[\r\n]+/g, " ↵ ").replace(/[!-/:-@[-\x60{-~]/g, "\\$&");
}

function documentFormat(result: ExcelResult) {
  const counts = new Map<string, number>();
  for (const name of result.columns) counts.set(name, (counts.get(name) ?? 0) + 1);
  const labels = result.columns.map((name, i) => {
    const address = result.column_addresses?.[i];
    if (!name) return address ? address + "열" : (i + 1) + "번째 열";
    return literal(name) + (address && counts.get(name)! > 1
      ? " (" + address + "열)" : "");
  });
  const intro = [
    "# " + literal(result.document_title || (result.sheet || "Excel") + " 조회 보고서"),
    "## 조회 요약",
    [
      "- **시트** " + literal(result.sheet),
      result.query_description ? "- **조회 조건** " + literal(result.query_description) : "",
      "- **조회 결과** " + count.format(result.total) + "행 · " + count.format(labels.length) + "열",
    ].filter(Boolean).join("\n"),
    result.total ? "## 상세 내역" : "조건에 맞는 데이터가 없습니다.",
  ].join("\n\n");
  function item(row: Row, index: number) {
    return "### 항목 " + count.format(index + 1) + "\n\n" +
      labels.map((label, column) => "- **" + label + "** " + literal(row[column] ?? null)).join("\n");
  }
  return { intro, item };
}

export const ExcelDocument = memo(function ExcelDocument({ result, loadPage }: { result: ExcelResult; loadPage?: LoadPage }) {
  const [offset, setOffset] = useState(0);
  const clipboard = useExcelCopy();
  const size = Math.min(result.page_size || 20, 20, Math.max(1, Math.floor(300 / result.columns.length)));
  const end = Math.min(offset + size, result.total);
  const local = end <= result.rows.length;
  const page = useResource(local ? null : String(offset), signal => readPage(result, loadPage, offset, size, signal));
  const { intro, item } = useMemo(() => documentFormat(result), [result]);
  const rows = useMemo(() => local ? result.rows.slice(offset, end) : page.data,
    [local, result.rows, offset, end, page.data]);
  const source = useMemo(() => [intro, ...(rows ?? []).map((row, i) => item(row, offset + i))].join("\n\n"),
    [intro, rows, item, offset]);

  async function fullText(signal: AbortSignal, progress: (done: number, total: number) => void) {
    const items = await collectRows(result, loadPage, signal, 0, result.total, item, "\n\n", progress);
    return items ? intro + "\n\n" + items : intro;
  }

  return <>
    <div className="excel-pages">
      <ExcelCopyButton clipboard={clipboard} label="전체 Markdown 복사" build={fullText} />
      {clipboard.cancel && <button type="button" className="excel-result-insert" onClick={clipboard.cancel}>복사 취소</button>}
      {result.total > size && <>
        <button type="button" className="excel-result-insert" disabled={!offset} onClick={() => setOffset(offset - size)}>이전</button>
        <span>{count.format(offset + 1)}–{count.format(end)}행</span>
        <button type="button" className="excel-result-insert" disabled={end === result.total} onClick={() => setOffset(end)}>다음</button>
      </>}
      <span role={clipboard.error ? "alert" : "status"}>{clipboard.message}</span>
    </div>
    <article className="excel-document" key={offset} tabIndex={0} aria-label="조회 결과 문서">
      <Markdown source={source} />
      {page.error ? <InlineError error={page.error} onRetry={page.reload} />
        : !rows && <span role="status">불러오는 중…</span>}
    </article>
  </>;
});
