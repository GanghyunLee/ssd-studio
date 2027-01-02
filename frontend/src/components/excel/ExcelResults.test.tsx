import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ExcelResults, type ExcelResult } from "./ExcelResults";

const result: ExcelResult = {
  id: "r1",
  book_id: "b1",
  sheet: "매출",
  columns: ["월", "금액"],
  rows: [["1월", -5], ["2월", 0], ["3월", 8]],
  total: 3,
  chart: "bar",
};

describe("ExcelResults", () => {
  it("pages through a snapshot and keeps resized columns when moving or jumping", async () => {
    const data = { ...result, chart: null, page_size: 2, total: 5, rows: result.rows.slice(0, 2) };
    const loadPage = vi.fn(async (_id: string, offset: number) => ({
      ...data, offset, rows: offset === 2 ? [["3월", 8], ["4월", 9]] : [["5월", 10]],
    }));
    render(<ExcelResults result={data} loadPage={loadPage} onInsert={vi.fn()} inserting={false} inserted={false} />);
    const handle = screen.getByRole("separator", { name: "1열 너비 조절" });
    fireEvent.keyDown(handle, { key: "ArrowRight" });
    expect(screen.getByRole("button", { name: "이전" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "다음" }));
    expect(await screen.findByText("4월")).toBeVisible();
    expect(loadPage).toHaveBeenCalledWith("r1", 2, 2, expect.any(AbortSignal));
    expect(handle).toHaveAttribute("aria-valuenow", "64");
    const input = screen.getByRole("spinbutton", { name: "페이지 번호" });
    input.focus();
    fireEvent.change(input, { target: { value: "3" } });
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    expect(loadPage).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(input, { key: "Enter" });
    expect(await screen.findByText("5월")).toBeVisible();
    expect(input).toHaveFocus();
    expect(screen.getByRole("button", { name: "다음" })).toBeDisabled();
  });

  it("keeps the current row in the selected page when changing display mode", () => {
    const rows = Array.from({ length: 500 }, (_, i) => [i + 1]);
    const data = { ...result, chart: null, columns: ["ID"], rows, total: rows.length, page_size: 500 };
    render(<ExcelResults result={data} loadPage={vi.fn()} onInsert={vi.fn()} inserting={false} inserted={false} />);
    const select = screen.getByRole("combobox", { name: "표시 행" });
    fireEvent.change(select, { target: { value: "100" } });
    fireEvent.click(screen.getByRole("button", { name: "다음" }));
    fireEvent.change(select, { target: { value: "25" } });
    expect(screen.getByText("101–125행")).toBeVisible();
    fireEvent.change(select, { target: { value: "all" } });
    const region = screen.getByRole("region", { name: "결과 표 스크롤 영역" });
    expect(region.scrollTop).toBe(100 * 28);
    fireEvent.scroll(region, { target: { scrollTop: 150 * 28 } });
    fireEvent.change(select, { target: { value: "50" } });
    expect(screen.getByText("151–200행")).toBeVisible();
    expect(region.scrollTop).toBe(0);
    fireEvent.change(select, { target: { value: "500" } });
  });

  it("offers continuous scrolling without rendering all rows and remembers the setting", async () => {
    const rows = (offset: number, size: number) => Array.from({ length: size }, (_, i) => [`행-${offset + i}`]);
    const data = { ...result, columns: ["A"], chart: null, page_size: 100, total: 100_005, rows: rows(0, 100) };
    const loadPage = vi.fn(async (_id: string, offset: number, size: number) => ({
      ...data, offset, rows: rows(offset, Math.min(data.total - offset, size)),
    }));
    const props = { result: data, loadPage, onInsert: vi.fn(), inserting: false, inserted: false };
    const { rerender } = render(<ExcelResults {...props} />);
    const select = screen.getByRole("combobox", { name: "표시 행" });
    fireEvent.change(select, { target: { value: "25" } });
    expect(screen.getAllByRole("cell")).toHaveLength(25);
    fireEvent.change(select, { target: { value: "all" } });
    const region = screen.getByRole("region", { name: "결과 표 스크롤 영역" });
    fireEvent.scroll(region, { target: { scrollTop: 99_990 * 28 } });
    expect(await screen.findByText("행-100004")).toBeVisible();
    expect(screen.queryByText("행-0")).toBeNull();
    expect(screen.getAllByRole("cell").length).toBeLessThan(40);
    rerender(<ExcelResults {...props} result={{ ...data, id: "r2" }} />);
    expect(screen.getByRole("combobox", { name: "표시 행" })).toHaveValue("all");
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "500" } });
  });

  it("reports expired result pages without substituting rows from another table", async () => {
    const data = { ...result, chart: null, page_size: 3, total: 6 };
    const loadPage = vi.fn().mockRejectedValueOnce(new Error("결과가 만료됐습니다."))
      .mockResolvedValue({ ...data, offset: 3, id: "other", rows: [["외부 행"], [1], [2]] });
    render(<ExcelResults result={data} loadPage={loadPage} onInsert={vi.fn()} inserting={false} inserted={false} />);
    fireEvent.click(screen.getByRole("button", { name: "다음" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("결과가 만료됐습니다.");
    fireEvent.click(screen.getByRole("button", { name: "다시 시도" }));
    expect(await screen.findByText(/조회 결과가 일치하지 않습니다/)).toBeVisible();
    expect(screen.queryByText("외부 행")).toBeNull();
  });

  it("resizes just the dragged column and keeps widths local to the result", () => {
    const data = { ...result, column_addresses: ["A", "ALL"] };
    const actions = { onInsert: vi.fn(), inserting: false, inserted: false };
    const { rerender } = render(<ExcelResults result={data} {...actions} />);
    fireEvent.click(screen.getByRole("tab", { name: "표" }));
    const table = screen.getByRole("table");
    const headers = within(table).getAllByRole("columnheader");
    headers.forEach((cell, i) => {
      vi.spyOn(cell, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 100 + i * 20, 30));
    });
    const handle = screen.getByRole("separator", { name: "ALL열 너비 조절" });
    handle.setPointerCapture = vi.fn();
    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 220, button: 0 });
    expect(handle.setPointerCapture).toHaveBeenCalledWith(1);
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 260 });
    fireEvent.lostPointerCapture(handle, { pointerId: 1 });
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 320 });
    const widths = () => Array.from(table.querySelectorAll("col"), (col) => col.style.width);
    expect(widths()).toEqual(["100px", "160px"]);
    expect(table.style.width).toBe("260px");

    const first = screen.getByRole("separator", { name: "A열 너비 조절" });
    fireEvent.keyDown(handle, { key: "Home" });
    expect(first).toHaveFocus();
    fireEvent.keyDown(first, { key: "ArrowLeft" });
    fireEvent.keyDown(first, { key: "End" });
    expect(handle).toHaveFocus();
    fireEvent.click(screen.getByRole("tab", { name: "차트" }));
    fireEvent.click(screen.getByRole("tab", { name: "표" }));
    expect(widths()).toEqual(["92px", "160px"]);
    rerender(<ExcelResults result={{ ...data, id: "r2", chart: null }} {...actions} />);
    expect(screen.getByRole("table").style.width).toBe("");
  });

  it("labels duplicate and blank headers by absolute column, including when the query matches no rows", () => {
    render(<ExcelResults result={{
      ...result, chart: null, header_row: 12, column_addresses: ["C", "D", "AA", null],
      columns: ["ID", "", "ID", "합계"], rows: [], total: 0,
    }} onInsert={vi.fn()} inserting={false} inserted={false} />);
    expect(screen.getByText("헤더 12행")).toBeVisible();
    expect(screen.getByText("표시할 행이 없습니다.")).toBeVisible();
    const headers = within(screen.getByRole("table")).getAllByRole("columnheader");
    expect(headers.map((header) => header.textContent)).toEqual(["C ID", "D", "AA ID", "합계"]);
    expect(within(headers[1]!).getByTitle("원본 열 D")).toBeVisible();
  });

  it("distinguishes unnamed or duplicate chart columns by their original addresses", () => {
    const data = { ...result, columns: ["", ""], header_row: 0, column_addresses: ["F", "AA"] };
    const { rerender } = render(<ExcelResults result={data} onInsert={vi.fn()} inserting={false} inserted={false} />);
    expect(screen.getByRole("img", { name: "F열별 AA열 막대 차트" })).toBeVisible();
    rerender(<ExcelResults result={{ ...data, header_row: 4, columns: ["수량", "수량"] }}
      onInsert={vi.fn()} inserting={false} inserted={false} />);
    expect(screen.getByRole("img", { name: "수량(F열)별 수량(AA열) 막대 차트" })).toBeVisible();
  });

  it("shows a new chart automatically and switches to its data with the keyboard", () => {
    const { rerender } = render(<ExcelResults result={result} onInsert={vi.fn()} inserting={false} inserted={false} />);
    const chartTab = screen.getByRole("tab", { name: "차트" });
    const tableTab = screen.getByRole("tab", { name: "표" });
    expect(chartTab).toHaveAttribute("aria-selected", "true");
    const chart = screen.getByRole("img", { name: "월별 금액 막대 차트" });
    const baseline = Number(chart.querySelector(".excel-result-zero")?.getAttribute("y1"));
    const negativeBar = chart.querySelector('[data-negative="true"] rect');
    expect(Number(negativeBar?.getAttribute("y"))).toBe(baseline);
    expect(Number(negativeBar?.getAttribute("height"))).toBeGreaterThan(0);

    chartTab.focus();
    fireEvent.keyDown(chartTab, { key: "ArrowLeft" });
    expect(tableTab).toHaveFocus();
    expect(tableTab).toHaveAttribute("aria-selected", "true");
    expect(within(screen.getByRole("table")).getByRole("cell", { name: "-5" })).toBeVisible();

    rerender(<ExcelResults result={{ ...result, id: "r2", chart: "line" }} onInsert={vi.fn()} inserting={false} inserted={false} />);
    const line = screen.getByRole("img", { name: "월별 금액 선 차트" });
    expect(line.querySelector("polyline")).toBeInTheDocument();
    expect(line.querySelectorAll("circle")).toHaveLength(3);
  });

  it("requires an explicit insertion and displays the supplied insertion state", () => {
    const onInsert = vi.fn();
    const { rerender } = render(<ExcelResults result={result} onInsert={onInsert} inserting={false} inserted={false} />);
    expect(onInsert).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Excel에 차트 삽입" }));
    expect(onInsert).toHaveBeenCalledTimes(1);

    rerender(<ExcelResults result={result} onInsert={onInsert} inserting inserted={false} />);
    expect(screen.getByRole("button", { name: "삽입 중…" })).toBeDisabled();
    rerender(<ExcelResults result={result} onInsert={onInsert} inserting={false} inserted />);
    expect(screen.getByRole("button", { name: "Excel에 삽입됨" })).toBeDisabled();
  });

  it("keeps a truncated table readable when there is no valid chart", () => {
    render(<ExcelResults result={{ ...result, rows: [["1월", true], [null, 0]], total: 250 }}
      onInsert={vi.fn()} inserting={false} inserted={false} />);
    expect(screen.queryByRole("tab", { name: "차트" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Excel에 차트 삽입" })).not.toBeInTheDocument();
    expect(screen.getByText("전체 250행 중 처음 2행 표시")).toBeVisible();
    expect(screen.getByRole("cell", { name: "true" })).toBeVisible();
    expect(screen.getByRole("cell", { name: "0" })).toBeVisible();
  });

  it("identifies a partial snapshot even when the local rows span multiple pages", () => {
    const rows = Array.from({ length: 501 }, (_, index) => [index + 1, index]);
    render(<ExcelResults result={{ ...result, chart: null, rows, total: 1_000 }}
      onInsert={vi.fn()} inserting={false} inserted={false} />);
    expect(screen.getByText("전체 1,000행 중 처음 501행 표시")).toBeVisible();
    expect(screen.getByRole("button", { name: "전체 표 복사" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "다음" }));
    expect(screen.getByRole("cell", { name: "501" })).toBeVisible();
  });

  it("shows the table when document metadata has no associated sheet", () => {
    render(<ExcelResults result={{ ...result, chart: null, sheet: null, document_title: "매출 요약" }}
      onInsert={vi.fn()} inserting={false} inserted={false} />);
    expect(screen.getByRole("tab", { name: "표" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("table")).toBeVisible();
  });

  it("reports the number of chart points shown", () => {
    const rows = Array.from({ length: 101 }, (_, index) => [`항목 ${index}`, index]);
    render(<ExcelResults result={{ ...result, rows, total: rows.length }}
      onInsert={vi.fn()} inserting={false} inserted={false} />);
    expect(screen.getByText("처음 100개 표시 · 제공된 값 101개")).toBeVisible();
  });
});
