import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { DbAnalysis } from "./DbAnalysis";
import { compareResults, groupResults, statistics } from "./dbResultAnalysis";

const result = {
  columns: ["id", "zone", "value"],
  rows: [["a", "east", "-3"], ["a", "west", "10"], ["b", "east", null]],
  truncated: false,
};

it("matches composite keys by exact text after column reordering, independent of row order", () => {
  const base = { ...result, columns: ["value", "id", "zone"], rows: [["10", "a", "west"], ["3", "a", "east"], ["", "B", "east"]] };
  expect(compareResults(base, result, [0, 1])).toEqual([
    { kind: "변경", previous: ["a", "east", "3"], current: ["a", "east", "-3"] },
    { kind: "추가", current: ["b", "east", null] },
    { kind: "삭제", previous: ["B", "east", ""] },
  ]);
  expect(compareResults(result, { ...result, rows: result.rows.toReversed() }, [0, 1])).toEqual([]);
});

it("rejects ambiguous keys, differing schemas and duplicate columns", () => {
  expect(compareResults(result, result, [])).toContain("하나 이상");
  expect(compareResults(result, result, [2])).toContain("NULL");
  expect(compareResults(result, result, [0])).toContain("중복 키");
  expect(compareResults(result, { ...result, columns: ["a", "b"] }, [0])).toContain("열 이름과 개수");
  expect(compareResults({ ...result, columns: ["a", "a"] }, result, [0])).toContain("중복된 열");
});

it("chooses a baseline, warns on truncation and highlights only changed cells", async () => {
  const user = userEvent.setup();
  const others = [
    { id: 1, label: "SQL 1", result },
    { id: 2, label: "SQL 2", result: { ...result, rows: [["a", "east", "1"], ["b", "east", ""], ["c", "east", "2"]], truncated: true } },
  ];
  const view = render(<DbAnalysis active others={others} result={result} />);
  await user.click(screen.getByRole("button", { name: "결과 비교" }));
  expect(screen.getByRole("alert")).toHaveTextContent("중복 키");
  await user.click(screen.getByRole("checkbox", { name: "zone" }));
  expect(screen.getByText(/차이가 없습니다/)).toBeVisible();
  await user.selectOptions(screen.getByLabelText("기준 탭"), "2");
  expect(screen.getByText(/잘린 결과/)).toBeVisible();
  const changes = screen.getByRole("table", { name: "달라진 행" });
  expect(screen.getByText("변경 2행")).toBeVisible();
  expect(screen.getByText("추가 1행")).toBeVisible();
  expect(screen.getByText("삭제 1행")).toBeVisible();
  expect(changes.querySelectorAll("del")).toHaveLength(2);
  expect(changes.querySelector("ins")).toHaveTextContent("-3");
  expect(changes).toHaveTextContent('"" → NULL');
  view.rerender(<DbAnalysis active={false} others={others} result={result} />);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("keeps NULLs, blank text, unsafe magnitudes, hex and invalid numbers out of numeric summaries", () => {
  expect(statistics(["", " ", null, "0x10", "1e310", "1e-400", "1,500", "9007199254740993", "0.1234567891234567", ".2e1", "-4", "+0"]))
    .toEqual({ nulls: 1, excluded: 8, numbers: 3, 합계: -2, 평균: -2 / 3, 최솟값: -4, 최댓값: 2 });
  expect(statistics([null, "a"]).합계).toBeNull();
});

it("keeps NULL distinct from literal NULL in pivot counts and bounds the number of groups", () => {
  const data = { ...result, rows: [["a", null], ["a", "NULL"], ["b", null]] };
  expect(groupResults(data, 0, 1, "행 수", 0)).toEqual({
    columns: [null, "NULL"], excluded: 0, rows: [{ label: "a", values: [1, 1] }, { label: "b", values: [1, 0] }],
  });
  const wide = { ...data, rows: Array.from({ length: 31 }, (_, i) => ["a", String(i)]) };
  expect(groupResults(wide, 0, 1, "행 수", 0)).toContain("30개");
});

it("aggregates chart values, pivots by category and shows column statistics locally", async () => {
  const user = userEvent.setup();
  render(<DbAnalysis active others={[]} result={{ ...result, truncated: true }} />);
  await user.click(screen.getByRole("button", { name: "차트·피벗·통계" }));
  expect(screen.getByText(/잘린 결과/)).toBeVisible();
  await user.selectOptions(screen.getByLabelText("집계"), "합계");
  const chart = within(screen.getByRole("table", { name: "범주별 막대 차트" }));
  expect(chart.getByText("7")).toBeVisible();
  expect(screen.getByText(/1행을 제외/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "피벗" }));
  const pivot = screen.getByRole("table", { name: "피벗 결과" });
  expect(within(pivot).getByText("-3")).toBeVisible();
  expect(within(pivot).getByText("10")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "통계" }));
  const stats = within(screen.getByRole("table", { name: "열별 통계" }));
  const row = stats.getByRole("row", { name: /3\. value/ });
  expect(within(row).getAllByRole("cell").map((entry) => entry.textContent))
    .toEqual(["3. value", "2", "1", "0", "7", "3.5", "-3", "10"]);
});

it("pages all changes and resets the page after a key change", async () => {
  const user = userEvent.setup();
  const current = { ...result, rows: Array.from({ length: 26 }, (_, i) => [String(i), "east", "1"]) };
  render(<DbAnalysis active result={current} others={[{ id: 1, label: "SQL 1", result: { ...result, rows: [] } }]} />);
  await user.click(screen.getByRole("button", { name: "결과 비교" }));
  expect(screen.getByText("추가 26행")).toBeVisible();
  expect(screen.queryByRole("cell", { name: "25" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "다음" }));
  expect(screen.getByRole("cell", { name: "25" })).toBeVisible();
  await user.click(screen.getByRole("checkbox", { name: "zone" }));
  expect(screen.getByRole("button", { name: "이전" })).toBeDisabled();
});
