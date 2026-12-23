import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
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
