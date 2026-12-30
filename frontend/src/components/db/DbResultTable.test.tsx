import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { resultView } from "./dbResultView";
import { dbResultCsv, DbResultTable } from "./DbResultTable";

const result = { columns: ["=헤더", "text"], rows: [["  +1", "a,\"b\"\n줄"], ["\t=1", null]], truncated: false };

afterEach(() => vi.unstubAllGlobals());

it("exports UTF-8 CSV with escaped visible headers, multiline values, and inert formulas", () => {
  expect(dbResultCsv(result)).toBe('\ufeff"\'=헤더","text"\r\n"\'  +1","a,""b""\n줄"\r\n"\'\t=1",""\r\n');
});

it("writes and closes the file selected by the native picker", async () => {
  const user = userEvent.setup();
  const file = { write: vi.fn().mockResolvedValue(undefined), close: vi.fn().mockResolvedValue(undefined) };
  const picker = vi.fn().mockResolvedValue({ createWritable: () => Promise.resolve(file) });
  vi.stubGlobal("showSaveFilePicker", picker);
  render(<DbResultTable result={result} />);
  await user.click(screen.getByRole("button", { name: "CSV 저장" }));
  expect(picker).toHaveBeenCalledWith(expect.objectContaining({ suggestedName: "query-result.csv" }));
  expect(file.write).toHaveBeenCalledWith(expect.objectContaining({ type: "text/csv;charset=utf-8" }));
  await waitFor(() => expect(file.close).toHaveBeenCalledTimes(1));
});

it("allows picker cancellation without an error and reports failed saves", async () => {
  const user = userEvent.setup();
  const picker = vi.fn().mockRejectedValueOnce(new DOMException("Cancelled", "AbortError"))
    .mockRejectedValueOnce(new Error("파일을 열 수 없습니다"));
  vi.stubGlobal("showSaveFilePicker", picker);
  render(<DbResultTable result={result} />);
  const save = screen.getByRole("button", { name: "CSV 저장" });
  await user.click(save);
  await waitFor(() => expect(save).toBeEnabled());
  expect(screen.queryByRole("alert")).toBeNull();
  await user.click(save);
  expect(await screen.findByRole("alert")).toHaveTextContent("파일을 열 수 없습니다");
});

it("filters, sorts exact decimals, pins a column, and copies the visible rectangle safely", async () => {
  const user = userEvent.setup();
  const copy = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  const grid = { columns: ["name", "score"], rows: [
    ["=A", "9007199254740993"], ["a", "9007199254740992"], [null, "0"],
  ], truncated: false };
  render(<DbResultTable result={grid} elapsed={1250} />);
  const button = (name: string) => screen.getByRole("button", { name });
  await user.type(screen.getByLabelText("name 필터"), "a");
  await user.click(button("score 정렬"));
  await user.click(button("score 고정"));
  const cells = screen.getAllByRole("cell");
  expect(cells.map((cell) => cell.textContent)).toEqual(["9007199254740992", "a", "9007199254740993", "=A"]);
  await user.click(cells[0]!);
  await user.pointer([{ target: document.body, keys: "[MouseLeft>]" }, { target: cells[3]! }, "[/MouseLeft]"]);
  expect(screen.getByText("1행 × 1열")).toBeVisible();
  await user.keyboard("{Shift>}");
  await user.click(cells[3]!);
  await user.keyboard("{/Shift}");
  await user.click(button("범위 복사"));
  expect(copy).toHaveBeenCalledWith("9007199254740992\ta\r\n9007199254740993\t'=A");
  await user.click(button("셀 상세"));
  expect(screen.getByRole("dialog")).toHaveTextContent("=A");
  await user.keyboard("{Escape}");
  await user.click(button("표 초기화"));
  expect(screen.getAllByRole("cell")).toHaveLength(6);
  expect(button("범위 복사")).toBeDisabled();
  copy.mockRestore();
});

it("sorts scientific notation by magnitude without expanding the exponent", async () => {
  const user = userEvent.setup();
  const rows = ["1e+20", "2.0", "-1E-6", "0e9", "0.03"].map((value) => [value]);
  render(<DbResultTable result={{ columns: ["x"], rows, truncated: false }} />);
  await user.click(screen.getByRole("button", { name: "x 정렬" }));
  expect(screen.getAllByRole("cell").map((cell) => cell.textContent))
    .toEqual(["-1E-6", "0e9", "0.03", "2.0", "1e+20"]);
});

it("keeps plan errors visible before the result and renders the received rows", () => {
  render(<DbResultTable result={{ ...result, plan_error: "Oracle 커서 확인" }} />);
  expect(screen.getByRole("alert")).toHaveTextContent("Oracle 커서 확인");
  expect(screen.getByRole("region", { name: "실행 계획" }).compareDocumentPosition(
    screen.getByRole("region", { name: "조회 결과" })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

it("supports a keyboard-only selection and inspection", async () => {
  const user = userEvent.setup();
  render(<DbResultTable result={result} />);
  screen.getByRole("region", { name: "결과 표 스크롤" }).focus();
  await user.keyboard("{ArrowDown}{Shift>}{ArrowRight}{ArrowDown}{/Shift}");
  expect(screen.getByText("2행 × 2열")).toBeVisible();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("dialog")).toHaveTextContent("2행 · text");
});

it("reuses unchanged rows without mutating the query result used for analysis", () => {
  const grid = { ...result, rows: [["1", "a"], [null, "b"], ["1.0", "c"], ["2", "d"]] };
  const original = grid.rows.slice();
  expect(resultView(grid, {}, null, null).rows).toBe(grid.rows);
  const view = resultView(grid, {}, null, { column: 0, direction: -1 });
  expect(view.rows).toEqual([original[3], original[0], original[2], original[1]]);
  expect(view.rows[0]).toBe(original[3]);
  expect(grid.rows).toEqual(original);
});
