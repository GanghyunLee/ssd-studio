import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ExcelResults, type ExcelResult } from "./ExcelResults";

const result: ExcelResult = {
  id: "r", book_id: "b", sheet: "매출", columns: ["월", "금액"], column_addresses: ["B", "D"],
  rows: [["1월", -5], ["2월", 0], ["3월", 8]], total: 3, chart: null,
};
const actions = { onInsert: vi.fn(), inserting: false, inserted: false };
afterEach(() => { vi.unstubAllGlobals(); });

function mockClipboard() {
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  return writeText;
}

it("copies reverse drags and Shift selections without including address badges", async () => {
  const write = mockClipboard();
  render(<ExcelResults result={result} {...actions} />);
  const area = screen.getByRole("region", { name: "결과 표 스크롤 영역" });
  fireEvent.pointerDown(screen.getByText("8"), { pointerId: 2, button: 0 });
  fireEvent.pointerUp(window, { pointerId: 1 });
  fireEvent.pointerCancel(window, { pointerId: 3 });
  fireEvent.blur(screen.getByText("8"));
  fireEvent.pointerOver(screen.getByText("2월"), { pointerId: 2 });
  fireEvent.pointerUp(window, { pointerId: 2 });
  expect(area).toHaveFocus();
  expect(area.querySelectorAll("[data-selected]")).toHaveLength(4);
  fireEvent.keyDown(area, { key: "c", ctrlKey: true });
  await waitFor(() => expect(write).toHaveBeenCalledWith("2월\t0\r\n3월\t8"));
  fireEvent.pointerDown(screen.getByText("0"), { pointerId: 3, button: 0, shiftKey: true });
  fireEvent.pointerUp(window, { pointerId: 3 });
  fireEvent.click(screen.getByRole("button", { name: "선택 복사" }));
  await waitFor(() => expect(write).toHaveBeenLastCalledWith("0\r\n8"));
  fireEvent.keyDown(area, { key: "a", ctrlKey: true });
  fireEvent.keyDown(area, { key: "c", ctrlKey: true });
  await waitFor(() => expect(write).toHaveBeenLastCalledWith("월\t금액\r\n1월\t-5\r\n2월\t0\r\n3월\t8"));
});

it("copies every page with safe TSV escaping and rejects a mismatched snapshot", async () => {
  const write = mockClipboard();
  const data = { ...result, page_size: 2, rows: [["=A1", -5], ["a\tb", null]] };
  const loadPage = vi.fn().mockResolvedValueOnce({ ...data, offset: 2, rows: [["x\ny", 7]] })
    .mockResolvedValueOnce({ ...data, offset: 2, book_id: "wrong", rows: [["bad", 7]] });
  render(<ExcelResults result={data} loadPage={loadPage} {...actions} />);
  const copy = screen.getByRole("button", { name: "전체 표 복사" });
  expect(copy.querySelector(".lucide-clipboard-copy")).toBeInTheDocument();
  fireEvent.click(copy);
  await waitFor(() => expect(write).toHaveBeenCalledWith("월\t금액\r\n'=A1\t-5\r\n\"a\tb\"\t\r\n\"x\ny\"\t7"));
  expect(copy.querySelector(".lucide-clipboard-check")).toBeInTheDocument();
  fireEvent.click(copy);
  expect(await screen.findByRole("alert")).toHaveTextContent("조회 결과가 일치하지 않습니다");
  expect(write).toHaveBeenCalledTimes(1);
});

it("does not let a delayed page overwrite a newer copy from another result", async () => {
  const write = mockClipboard();
  const data = { ...result, page_size: 3, total: 4 };
  let finish!: (page: ExcelResult) => void;
  const loadPage = vi.fn(() => new Promise<ExcelResult>(resolve => { finish = resolve; }));
  render(<>
    <ExcelResults result={data} loadPage={loadPage} {...actions} />
    <ExcelResults result={{ ...result, id: "other", rows: [["새 항목", 9]], total: 1 }} {...actions} />
  </>);
  const buttons = screen.getAllByRole("button", { name: "전체 표 복사" });
  fireEvent.click(buttons[0]!);
  await waitFor(() => expect(loadPage).toHaveBeenCalledOnce());
  fireEvent.click(buttons[1]!);
  await waitFor(() => expect(write).toHaveBeenCalledWith("월\t금액\r\n새 항목\t9"));
  finish({ ...data, offset: 3, rows: [["이전 항목", 1]] });
  expect(await screen.findByText("복사 취소됨")).toBeVisible();
  expect(write).toHaveBeenCalledTimes(1);
});

it("lets Ctrl+C supersede a delayed whole-table copy on the same tab", async () => {
  const write = mockClipboard();
  const data = { ...result, page_size: 3, total: 4 };
  let finish!: (page: ExcelResult) => void;
  const loadPage = vi.fn(() => new Promise<ExcelResult>(resolve => { finish = resolve; }));
  render(<ExcelResults result={data} loadPage={loadPage} {...actions} />);
  fireEvent.click(screen.getByRole("button", { name: "전체 표 복사" }));
  await waitFor(() => expect(loadPage).toHaveBeenCalledOnce());
  fireEvent.pointerDown(screen.getByText("8"), { pointerId: 1, button: 0 });
  fireEvent.pointerUp(window, { pointerId: 1 });
  fireEvent.keyDown(screen.getByRole("region", { name: "결과 표 스크롤 영역" }), { key: "c", ctrlKey: true });
  expect(await screen.findByText("선택 복사 완료")).toBeVisible();
  await act(async () => finish({ ...data, offset: 3, rows: [["이전 항목", 1]] }));
  expect(write).toHaveBeenCalledExactlyOnceWith("8");
  expect(screen.getByText("선택 복사 완료")).toBeVisible();
});

it("finishes an in-flight write before the next one and reports their outcomes independently", async () => {
  const write = mockClipboard();
  let finish!: () => void;
  write.mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve; }))
    .mockRejectedValueOnce(new Error("두 번째 복사 실패"));
  render(<>
    <ExcelResults result={result} {...actions} />
    <ExcelResults result={{ ...result, id: "other", rows: [["새 항목", 9]], total: 1 }} {...actions} />
  </>);
  const buttons = screen.getAllByRole("button", { name: "전체 표 복사" });
  fireEvent.click(buttons[0]!);
  await waitFor(() => expect(write).toHaveBeenCalledOnce());
  await act(async () => { fireEvent.click(buttons[1]!); });
  expect(write).toHaveBeenCalledOnce();
  await act(async () => finish());
  expect(write).toHaveBeenCalledTimes(2);
  expect(screen.getByText("전체 표 복사 완료")).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("두 번째 복사 실패");
});

it.each(["manual", "superseded"])("cancels queued writes immediately (%s)", async mode => {
  const write = mockClipboard();
  let finish!: () => void;
  write.mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve; }));
  render(<>
    <ExcelResults result={result} {...actions} />
    <ExcelResults result={{ ...result, id: "other" }} {...actions} />
    <ExcelResults result={{ ...result, id: "third" }} {...actions} />
  </>);
  const buttons = screen.getAllByRole("button", { name: "전체 표 복사" });
  fireEvent.click(buttons[0]!);
  await waitFor(() => expect(write).toHaveBeenCalledOnce());
  await act(async () => { fireEvent.click(buttons[1]!); });
  if (mode === "manual") fireEvent.click(screen.getByRole("button", { name: "복사 취소" }));
  else fireEvent.click(buttons[2]!);
  expect(buttons[1]).toBeEnabled();
  expect(screen.getByText("복사 취소됨")).toBeVisible();
  await act(async () => finish());
  expect(write).toHaveBeenCalledTimes(mode === "manual" ? 1 : 2);
});

it("cancels large copies before touching the clipboard", async () => {
  const write = mockClipboard();
  const data = { ...result, page_size: 3, total: 100 };
  const loadPage = vi.fn((_id: string, _offset: number, _size: number, signal: AbortSignal) =>
    new Promise<ExcelResult>((_, reject) => signal.addEventListener("abort", () => reject(signal.reason))));
  render(<ExcelResults result={data} loadPage={loadPage} {...actions} />);
  fireEvent.click(screen.getByRole("button", { name: "전체 표 복사" }));
  expect(await screen.findByText(/3 \/ 100행/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "복사 취소" }));
  expect(await screen.findByText("복사 취소됨")).toBeVisible();
  expect(write).not.toHaveBeenCalled();
});

it("opens requested Markdown with inert workbook text and copies all entries", async () => {
  const write = mockClipboard();
  const data = { ...result, document_title: "매출 보고서", query_description: "D열 ≥ 0",
    page_size: 1, total: 2, rows: [["![x](https://example.com)", 7]] };
  const loadPage = vi.fn().mockResolvedValue({ ...data, offset: 1, rows: [["마지막", 12]] });
  render(<ExcelResults result={data} loadPage={loadPage} {...actions} />);
  expect(screen.getByRole("tab", { name: "문서" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("heading", { name: "매출 보고서" })).toBeVisible();
  const report = screen.getByRole("article");
  expect(report).toHaveTextContent("D열 ≥ 0");
  expect(report).toHaveTextContent("![x](https://example.com)");
  expect(report.querySelector("a, img")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "전체 Markdown 복사" }));
  await waitFor(() => expect(write).toHaveBeenCalledWith(expect.stringContaining("**월** 마지막")));
  fireEvent.click(screen.getByRole("button", { name: "다음" }));
  expect(await screen.findByText(/마지막/)).toBeVisible();
  fireEvent.click(screen.getByRole("tab", { name: "표" }));
  expect(screen.getByRole("table")).toBeVisible();
});
