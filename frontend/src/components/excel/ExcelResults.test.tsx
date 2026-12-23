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

  it("reports the number of chart points shown", () => {
    const rows = Array.from({ length: 101 }, (_, index) => [`항목 ${index}`, index]);
    render(<ExcelResults result={{ ...result, rows, total: rows.length }}
      onInsert={vi.fn()} inserting={false} inserted={false} />);
    expect(screen.getByText("처음 100개 표시 · 제공된 값 101개")).toBeVisible();
  });
});
