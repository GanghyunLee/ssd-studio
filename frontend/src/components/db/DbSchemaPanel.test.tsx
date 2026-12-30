import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { DbColumns, DbIndexes, DbSchema } from "../../api/studio";
import { jsonResponse, renderStudio } from "../../test/harness";
import { StudioDock } from "../ui/StudioDock";
import { DbSchemaPanel } from "./DbSchemaPanel";

const schema = "/api/studio/db/schema";
const columnSearch = "/api/studio/db/columns";
const indexPath = "/api/studio/db/indexes";
const list: DbSchema = { engine: "mysql", tables: ["orders", "invoices"], table_comment: null, columns: [], truncated: false };
const fields: DbSchema = { ...list, tables: [], columns: [
  { name: "Order ID", type: "INT", nullable: false, comment: null },
  { name: "qty", type: "INT", nullable: true, comment: null },
] };
const emptyIndexes: DbIndexes = {
  engine: "mysql", table: "orders", primary_key: null, unique_keys: [], indexes: [], truncated: false,
};
const search = (name = "테이블 검색") => screen.getByRole("searchbox", { name });
const mode = () => screen.getByRole("combobox", { name: "검색 대상" });
const picker = (name: string) => screen.findByRole("button", { name });
const showIndexes = () => screen.getByRole("button", { name: "키·인덱스 보기" });

function defer() {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  return { pending, release };
}

function Harness({ onPreview }: { onPreview: (table: string) => void }) {
  const [source, setSource] = useState("s1");
  const [locked, setLocked] = useState(false);
  return <>
    <button onClick={() => setSource("s2")}>소스 변경</button>
    <button onClick={() => setLocked(true)}>잠금</button>
    <DbSchemaPanel sourceId={source} locked={locked} onPreview={onPreview} />
  </>;
}

describe("DB schema browser", () => {
  it("loads Oracle settings only on first display and retains edits when hidden", async () => {
    function Browser() {
      const [visible, show] = useState(false);
      return <>
        <button onClick={() => show(!visible)}>toggle</button>
        <DbSchemaPanel sourceId="s1" visible={visible} locked={false} onScope={vi.fn()} onPreview={vi.fn()} />
      </>;
    }
    const path = "/api/studio/db/sources/s1";
    const { calls } = renderStudio(<Browser />, { routes: {
      [`GET ${path}`]: { engine: "oracle" },
      "POST /api/studio/db/catalog": { names: ["MFG"], truncated: false },
    } });
    const toggle = screen.getByText("toggle");
    await act(async () => {});
    expect(calls.filter(call => call.path === path)).toHaveLength(0);
    fireEvent.click(toggle);
    const owner = await screen.findByLabelText("MFG 전체");
    fireEvent.click(owner);
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    expect(screen.getByLabelText("MFG 전체")).toBeChecked();
    expect(calls.filter(call => call.path === path)).toHaveLength(1);
  });

  it("clamps pointer and keyboard resizing to the available dock width", () => {
    let measure!: () => void;
    vi.stubGlobal("ResizeObserver", class {
      constructor(callback: () => void) { measure = callback; }
      observe() {}
      disconnect() {}
    });
    try {
      render(<StudioDock title="DB 탐색기" label="데이터베이스 탐색" inspector={() => "Tree"}>SQL</StudioDock>);
      const handle = screen.getByRole("separator", { name: "탐색기 너비" });
      const body = handle.parentElement!;
      let available = 1000;
      Object.defineProperty(body, "clientWidth", { get: () => available });
      act(() => measure());
      handle.setPointerCapture = vi.fn();
      handle.hasPointerCapture = vi.fn(() => true);
      fireEvent.pointerDown(handle, { pointerId: 1 });
      expect(handle.setPointerCapture).toHaveBeenCalledWith(1);
      fireEvent.pointerMove(handle, { pointerId: 1, clientX: 380 });
      expect(handle).toHaveAttribute("aria-valuenow", "380");
      available = 600;
      act(() => measure());
      expect(handle).toHaveAttribute("aria-valuemax", "276");
      expect(handle).toHaveAttribute("aria-valuenow", "276");
      fireEvent.keyDown(handle, { key: "ArrowLeft" });
      expect(body.style.getPropertyValue("--dock-width")).toBe("256px");
      fireEvent.pointerMove(handle, { pointerId: 1, clientX: 50 });
      expect(handle).toHaveAttribute("aria-valuenow", "230");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("defers the catalog after late settings and pauses search while the dock is collapsed", async () => {
    const settings = defer();
    const { calls } = renderStudio(<StudioDock title="DB 탐색기" label="데이터베이스 탐색" inspector={(expanded) =>
      <DbSchemaPanel visible={expanded} sourceId="s1" locked={false} onScope={vi.fn()} onPreview={vi.fn()} />
    }>SQL</StudioDock>, { routes: {
      "GET /api/studio/db/sources/s1": async () => { await settings.pending; return { engine: "oracle" }; },
      "POST /api/studio/db/catalog": { names: ["MFG"], truncated: false },
      [`POST ${schema}`]: list,
    } });
    fireEvent.click(screen.getByRole("button", { name: "현재 범위 검색" }));
    await picker("orders");
    await act(async () => settings.release());
    const catalog = () => calls.filter(({ path }) => path.endsWith("/catalog"));
    expect(catalog()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "범위 선택" }));
    await screen.findByRole("button", { name: "MFG 펼치기" });
    vi.useFakeTimers();
    try {
      fireEvent.change(search("스키마 검색"), { target: { value: "mf" } });
      fireEvent.click(screen.getByRole("button", { name: "탐색기 접기" }));
      await act(async () => vi.advanceTimersByTimeAsync(400));
      expect(catalog()).toHaveLength(1);
      fireEvent.click(screen.getByRole("button", { name: "탐색기 펼치기" }));
      await act(async () => vi.advanceTimersByTimeAsync(400));
      expect(catalog()).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("pauses a pending search when returning to scope selection", async () => {
    const { calls } = renderStudio(<DbSchemaPanel sourceId="s1" locked={false} onScope={vi.fn()}
      onPreview={vi.fn()} />, { routes: {
      "GET /api/studio/db/sources/s1": { engine: "oracle" },
      "POST /api/studio/db/catalog": { names: ["MFG"], truncated: false },
      [`POST ${schema}`]: list,
    } });
    await screen.findByRole("button", { name: "MFG 펼치기" });
    const current = screen.getByRole("button", { name: "현재 범위 검색" });
    fireEvent.click(current);
    await picker("orders");
    const reads = () => calls.filter(({ path }) => path === schema);
    vi.useFakeTimers();
    try {
      fireEvent.change(search(), { target: { value: "ord" } });
      fireEvent.click(screen.getByRole("button", { name: "범위 선택" }));
      await act(async () => vi.advanceTimersByTimeAsync(300));
      expect(reads()).toHaveLength(1);
      fireEvent.click(current);
      await act(async () => vi.advanceTimersByTimeAsync(300));
      expect(reads().map((c) => c.body)).toEqual([{ source_id: "s1" }, { source_id: "s1", search: "ord" }]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("opens an agent candidate without listing tables or executing SQL", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<DbSchemaPanel sourceId="s1" locked={false} onPreview={vi.fn()}
      candidates={{ column_names: [{ table: "QA.ORDERS", column: "qty" }], truncated: true }} />, {
      routes: { [`POST ${schema}`]: fields },
    });
    await user.click(screen.getByText(/에이전트 열 후보/));
    await user.click(screen.getByRole("button", { name: "QA.ORDERS · qty" }));
    expect(await screen.findByRole("row", { current: true })).toHaveTextContent("qty");
    expect(calls.filter((call) => call.path.startsWith("/api/studio/db/")).map((call) => call.body))
      .toEqual([{ source_id: "s1", table: "QA.ORDERS" }]);
  });

  it("searches on the server with literal input and restores the default list when cleared", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${schema}`]: ({ body }: { body: { search?: string; table?: string } }) => {
        if (body.table) return fields;
        if (!body.search) return list;
        return body.search === "Sa%_" ? { ...list, tables: ["SA%_2026"], truncated: true } : { ...list, tables: [] };
      },
    } });
    await user.type(search(), "Sa%_");
    expect(screen.getByRole("status")).toHaveTextContent("테이블 검색 중");
    await user.click(await picker("SA%_2026"));
    expect(await screen.findByText(/1,000개만/)).toBeVisible();
    expect(await screen.findByRole("table", { name: "SA%_2026 열" })).toBeVisible();
    expect(screen.getByRole("button", { name: "관계도 보기" })).toBeEnabled();
    await user.type(search(), "x");
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByRole("button", { name: "관계도 보기" })).toBeNull();
    expect(screen.queryByRole("button", { name: "50행 미리보기" })).toBeNull();
    expect(await screen.findByText("검색 결과가 없습니다.")).toBeVisible();
    await user.clear(search());
    expect(await screen.findByRole("button", { name: "orders" })).toBeVisible();
    expect(await picker("orders")).toHaveAttribute("aria-expanded", "false");
    expect(calls.filter(({ path }) => path === schema).map(({ body }) => body)).toEqual([
      { source_id: "s1", search: "Sa%_" }, { source_id: "s1", table: "SA%_2026" },
      { source_id: "s1", search: "Sa%_x" }, { source_id: "s1" },
    ]);
  });

  it("discards late results after a new search or a source switch", async () => {
    const user = userEvent.setup();
    let release!: () => void;
    const delayed = new Promise<void>((resolve) => { release = resolve; });
    const { calls } = renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${schema}`]: async ({ body }: { body: { search?: string; source_id: string } }) => {
        if (body.search === "or") return list;
        if (body.source_id === "s2") return { ...list, tables: ["current"] };
        await delayed;
        return { ...list, tables: ["obsolete"] };
      },
    } });
    const requests = () => calls.filter(({ path }) => path === schema);
    await user.type(search(), "o");
    await waitFor(() => expect(requests()).toHaveLength(1));
    await user.type(search(), "r");
    expect(requests()[0]?.signal?.aborted).toBe(true);
    await user.click(await picker("orders"));
    await user.click(screen.getByText("소스 변경"));
    expect(requests()[2]?.signal?.aborted).toBe(true);
    expect(search()).toHaveValue("");
    await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
    await act(async () => release());
    expect(await screen.findByRole("button", { name: "current" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "obsolete" })).toBeNull();
    expect(screen.queryByRole("button", { name: "관계도 보기" })).toBeNull();
  });

  it("keeps columns and relations on the latest selection when earlier columns arrive late", async () => {
    const user = userEvent.setup();
    let release!: () => void;
    const delayed = new Promise<void>((resolve) => { release = resolve; });
    renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${schema}`]: async ({ body }: { body: { table?: string } }) => {
        if (!body.table) return list;
        if (body.table === "orders") await delayed;
        return { ...fields, columns: [{ name: `${body.table}_id`, type: "INT" }] };
      },
      "POST /api/studio/db/relations": {
        relations: [
          { table: "orders", column: "user_id", referenced_table: "users", referenced_column: "id" },
          { table: "invoices", column: "account_id", referenced_table: "accounts", referenced_column: "id" },
        ],
        truncated: false,
      },
    } });
    await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
    await user.click(await picker("orders"));
    await user.click(await picker("invoices"));
    expect(await screen.findByRole("button", { name: "invoices_id" })).toBeVisible();
    await act(async () => release());
    expect(screen.queryByText("orders_id")).toBeNull();
    await user.click(screen.getByRole("button", { name: "관계도 보기" }));
    expect(await screen.findByRole("list", { name: "invoices 외래 키" })).toHaveTextContent("accounts");
    expect(screen.queryByText("users")).toBeNull();
  });

  it("copies raw column names, reports clipboard failures and previews only the selected table", async () => {
    const user = userEvent.setup();
    const preview = vi.fn();
    renderStudio(<Harness onPreview={preview} />, { routes: {
      [`POST ${schema}`]: ({ body }: { body: { table?: string } }) => body.table ? fields : list,
    } });
    await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
    await user.click(await picker("invoices"));
    await user.click(await screen.findByRole("button", { name: "Order ID 열 이름 복사" }));
    expect(await navigator.clipboard.readText()).toBe("Order ID");
    expect(await screen.findByText("열 이름을 복사했습니다.")).toBeVisible();
    const write = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("Denied"));
    try {
      await user.click(screen.getByRole("button", { name: "qty 열 이름 복사" }));
      expect(write).toHaveBeenCalledWith("qty");
      expect(await screen.findByRole("alert")).toHaveTextContent("복사하지 못했습니다");
    } finally {
      write.mockRestore();
    }
    const button = screen.getByRole("button", { name: "50행 미리보기" });
    await user.click(button);
    expect(preview).toHaveBeenCalledWith("invoices");
    await user.click(screen.getByText("잠금"));
    expect(button).toBeDisabled();
    expect(search()).toBeDisabled();
    expect(await picker("invoices")).toBeDisabled();
  });

  it("renders comments as text and distinguishes all three NULL states in column order", async () => {
    const user = userEvent.setup();
    const longComment = `<strong>${"가".repeat(470)}</strong>\n둘째 줄…`;
    const detail: DbSchema = { ...fields, table_comment: longComment, truncated: true, columns: [
      { ...fields.columns[0]!, comment: "주문 번호" }, fields.columns[1]!,
      { name: "note", type: "TEXT", nullable: null, comment: longComment },
    ] };
    renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${schema}`]: ({ body }: { body: { table?: string } }) => body.table ? detail : list,
    } });
    await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
    await user.click(await picker("orders"));
    const columns = await screen.findByRole("table", { name: "orders 열" });
    expect(screen.getByText("테이블 설명")).toBeVisible();
    expect(screen.getAllByText(/<strong>/)).toHaveLength(2);
    expect(columns.querySelector("strong")).toBeNull();
    const rows = within(columns).getAllByRole("row").slice(1);
    const expectedCells = [
      ["Order ID", "INT", "허용 안 함", "주문 번호"], ["qty", "INT", "허용", "—"],
      ["note", "TEXT", "미확인", /<strong>/],
    ];
    expect(rows).toHaveLength(expectedCells.length);
    for (const [index, names] of expectedCells.entries()) {
      const row = rows[index]!;
      expect(within(row).getAllByRole("cell")).toEqual(names.map((name) => within(row).getByRole("cell", { name })));
    }
    expect(screen.getByRole("status")).toHaveTextContent("열 또는 설명의 일부가 생략되었거나 설명이 잘렸습니다.");
  });

  it("searches literal column names across tables and highlights the exact selected detail row", async () => {
    const user = userEvent.setup();
    const response: DbColumns = { engine: "oracle", truncated: true, columns: [
      { table: "orders", column: "ID%_", type: "INT", comment: "주문 번호" },
      { table: "orders", column: "customer_id%_", type: "INT", comment: null },
      { table: "invoices", column: "ID%_", type: "INT", comment: null },
    ] };
    const { calls } = renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${columnSearch}`]: ({ body }: { body: { search: string } }) => body.search === "id%_"
        ? response : { ...response, columns: [], truncated: false },
      [`POST ${schema}`]: ({ body }: { body: { table: string } }) => ({ ...fields, columns: response.columns
        .filter(({ table }) => table === body.table)
        .map(({ column, type, comment }) => ({ name: column, type, comment, nullable: true })) }),
    } });
    await user.selectOptions(mode(), "column");
    const input = search("열 검색");
    expect(screen.getByText("열 이름의 일부를 입력하세요.")).toBeVisible();
    await user.type(input, "  ");
    expect(calls.filter(({ path }) => path === columnSearch)).toHaveLength(0);
    await user.clear(input);
    await user.type(input, "id%_");
    expect(screen.getByRole("status")).toHaveTextContent("열 검색 중");
    const matches = await screen.findByRole("list", { name: "열 검색 결과" });
    expect(screen.getByText("열 검색 결과의 일부가 생략되었거나 설명이 잘렸습니다.")).toBeVisible();
    const order = within(matches).getByRole("button", { name: "orders · ID%_" });
    const second = within(matches).getByRole("button", { name: "orders · customer_id%_" });
    const invoice = within(matches).getByRole("button", { name: "invoices · ID%_" });
    expect(order).toHaveTextContent("주문 번호");
    await user.click(order);
    const orders = await screen.findByRole("table", { name: "orders 열" });
    expect(within(orders).getByRole("row", { name: /^ID%_/ })).toHaveAttribute("aria-current", "true");
    await user.click(second);
    expect(order).not.toHaveAttribute("aria-current");
    expect(second).toHaveAttribute("aria-current", "true");
    expect(within(orders).getByRole("row", { name: /^ID%_/ })).not.toHaveAttribute("aria-current");
    expect(within(orders).getByRole("row", { name: /^customer_id%_/ })).toHaveAttribute("aria-current", "true");
    await user.click(invoice);
    const invoices = await screen.findByRole("table", { name: "invoices 열" });
    expect(orders).not.toBeInTheDocument();
    expect(within(invoices).getByRole("row", { name: /^ID%_/ })).toHaveAttribute("aria-current", "true");
    await user.type(input, "x");
    expect(invoices).not.toBeInTheDocument();
    expect(await screen.findByText("검색 결과가 없습니다.")).toBeVisible();
    expect(calls.filter(({ path }) => path.startsWith("/api/studio/db/")).map(({ path, body }) => ({ path, body }))).toEqual([
      { path: columnSearch, body: { source_id: "s1", search: "id%_" } },
      { path: schema, body: { source_id: "s1", table: "orders" } },
      { path: schema, body: { source_id: "s1", table: "invoices" } },
      { path: columnSearch, body: { source_id: "s1", search: "id%_x" } },
    ]);
  });

  it("retries column-search errors and discards late results after editing, changing mode or changing source", async () => {
    const user = userEvent.setup();
    const old = defer();
    let attempts = 0;
    const { calls } = renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${columnSearch}`]: async ({ body }: { body: { search: string } }) => {
        if (body.search === "q2" && ++attempts === 1) {
          return jsonResponse({ error: { code: "db_error", message: "열 조회에 실패했습니다." } }, 503);
        }
        if (body.search !== "q2") await old.pending;
        return { engine: "mysql", columns: [{ table: body.search === "q2" ? "current" : "obsolete",
          column: "qty", type: "INT", comment: null }], truncated: false };
      },
      [`POST ${schema}`]: { ...list, tables: ["table-search"] },
    } });
    const requests = () => calls.filter(({ path }) => path === columnSearch);
    await user.selectOptions(mode(), "column");
    await user.type(search("열 검색"), "q");
    await waitFor(() => expect(requests()).toHaveLength(1));
    await user.type(search("열 검색"), "2");
    expect(requests()[0]?.signal?.aborted).toBe(true);
    expect(await screen.findByRole("alert")).toHaveTextContent("열 조회에 실패했습니다.");
    await user.click(screen.getByRole("button", { name: "다시 시도" }));
    expect(await screen.findByRole("button", { name: "current · qty" })).toBeVisible();
    await user.type(search("열 검색"), "3");
    await waitFor(() => expect(requests()).toHaveLength(4));
    await user.selectOptions(mode(), "table");
    expect(requests()[3]?.signal?.aborted).toBe(true);
    expect(search()).toHaveValue("q23");
    expect(await screen.findByRole("button", { name: "table-search" })).toBeVisible();
    await user.selectOptions(mode(), "column");
    await waitFor(() => expect(requests()).toHaveLength(5));
    await user.click(screen.getByText("소스 변경"));
    expect(requests()[4]?.signal?.aborted).toBe(true);
    await act(async () => old.release());
    expect(mode()).toHaveValue("table");
    expect(search()).toHaveValue("");
    expect(screen.queryByRole("button", { name: /obsolete/ })).toBeNull();
  });

  it("explains when a matched column is outside the loaded details", async () => {
    const user = userEvent.setup();
    renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${columnSearch}`]: { engine: "mysql", truncated: false, columns: [
        { table: "orders", column: "tail_column", type: "INT", comment: null },
      ] },
      [`POST ${schema}`]: { ...fields, truncated: true },
    } });
    await user.selectOptions(mode(), "column");
    await user.type(search("열 검색"), "tail");
    await user.click(await screen.findByRole("button", { name: "orders · tail_column" }));
    expect(await screen.findByText("tail_column 열이 현재 상세 목록에 없습니다.")).toBeVisible();
    expect(within(screen.getByRole("table", { name: "orders 열" })).queryByRole("row", { current: true })).toBeNull();
  });

  it("loads key and index metadata on demand, retries failure and preserves ordered columns and directions", async () => {
    const user = userEvent.setup();
    const first = defer();
    let attempts = 0;
    const metadata: DbIndexes = { ...emptyIndexes, primary_key: { name: "pk", columns: ["Order ID", "qty"], index_name: "backing_pk" },
      unique_keys: [{ name: "uq", columns: ["qty", "Order ID"], index_name: "unique_index" }],
      indexes: [{ name: "unique_index", unique: true, columns: [
        { column: "qty", direction: "DESC" }, { column: "Order ID", direction: "ASC" },
        { column: "note", direction: null },
      ] }], truncated: true,
    };
    const { calls } = renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${schema}`]: ({ body }: { body: { table?: string } }) => body.table ? fields : list,
      [`POST ${indexPath}`]: async () => {
        if (++attempts > 1) return metadata;
        await first.pending;
        return jsonResponse({ error: { code: "db_error", message: "인덱스 조회에 실패했습니다." } }, 503);
      },
    } });
    await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
    await user.click(await picker("orders"));
    expect(await screen.findByRole("table", { name: "orders 열" })).toBeVisible();
    expect(calls.filter(({ path }) => path === indexPath)).toHaveLength(0);
    await user.click(showIndexes());
    const panel = screen.getByRole("region", { name: "키·인덱스" });
    expect(within(panel).getByRole("status")).toHaveTextContent("키·인덱스 불러오는 중");
    await act(async () => first.release());
    expect(await within(panel).findByRole("alert")).toHaveTextContent("인덱스 조회에 실패했습니다.");
    await user.click(within(panel).getByRole("button", { name: "다시 시도" }));
    expect(await within(panel).findByRole("heading", { name: "기본 키" })).toBeVisible();
    expect(within(panel).getByRole("heading", { name: "고유 제약 조건" })).toBeVisible();
    expect(within(panel).getByRole("heading", { name: "인덱스" })).toBeVisible();
    expect(within(panel).getByText("backing_pk").parentElement).toHaveTextContent("지원 인덱스 backing_pk");
    expect(within(panel).getByText("고유")).toBeVisible();
    const orderedColumns = (name: string) => within(within(panel).getByRole("list", { name })).getAllByRole("listitem")
      .map((item) => item.textContent);
    expect(orderedColumns("pk 열")).toEqual(["Order ID", "qty"]);
    expect(orderedColumns("uq 열")).toEqual(["qty", "Order ID"]);
    expect(orderedColumns("unique_index 열")).toEqual(["qty DESC", "Order ID ASC", "note 방향 미확인"]);
    expect(within(panel).getByRole("status")).toHaveTextContent("조회 한도나 지원 범위로 인해 일부 키 또는 인덱스가 생략되었습니다.");
    expect(calls.filter(({ path }) => path === indexPath).map(({ body }) => body)).toEqual([
      { source_id: "s1", table: "orders" }, { source_id: "s1", table: "orders" },
    ]);
    expect(calls.some(({ path }) => path.endsWith("/execute"))).toBe(false);
  });

  it("distinguishes complete and partial empty indexes and drops requests when the table, search or source changes", async () => {
    const user = userEvent.setup();
    const previous = defer();
    let visits = 0;
    const { calls } = renderStudio(<Harness onPreview={vi.fn()} />, { routes: {
      [`POST ${schema}`]: ({ body }: { body: { table?: string } }) => body.table ? fields : list,
      [`POST ${indexPath}`]: async ({ body }: { body: { table: string } }) => {
        if (body.table === "invoices") return { ...emptyIndexes, table: body.table };
        if (++visits === 2) return { ...emptyIndexes, truncated: true };
        await previous.pending;
        return { ...emptyIndexes, primary_key: { name: "obsolete_key", columns: ["qty"], index_name: null } };
      },
    } });
    const requests = () => calls.filter(({ path }) => path === indexPath);
    await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
    await user.click(await picker("orders"));
    await user.click(showIndexes());
    await user.click(await picker("invoices"));
    expect(requests()[0]?.signal?.aborted).toBe(true);
    expect(screen.queryByRole("region", { name: "키·인덱스" })).toBeNull();
    await user.click(showIndexes());
    const complete = screen.getByRole("region", { name: "키·인덱스" });
    expect(await within(complete).findByText("기본 키가 없습니다.")).toBeVisible();
    expect(within(complete).getByText("고유 제약 조건이 없습니다.")).toBeVisible();
    expect(within(complete).getByText("인덱스가 없습니다.")).toBeVisible();
    await user.click(await picker("orders"));
    await user.click(showIndexes());
    const partial = screen.getByRole("region", { name: "키·인덱스" });
    expect(await within(partial).findByText(/지원 범위로 인해/)).toBeVisible();
    expect(within(partial).queryByText(/없습니다/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "키·인덱스 닫기" }));
    await user.click(showIndexes());
    await user.type(search(), "o");
    expect(requests()[3]?.signal?.aborted).toBe(true);
    await user.click(await picker("orders"));
    await user.click(showIndexes());
    await user.click(screen.getByText("소스 변경"));
    expect(requests()[4]?.signal?.aborted).toBe(true);
    await act(async () => previous.release());
    expect(screen.queryByRole("region", { name: "키·인덱스" })).toBeNull();
    expect(screen.queryByText("obsolete_key")).toBeNull();
  });
});
