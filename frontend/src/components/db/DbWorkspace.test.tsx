import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { useAgentProviders } from "../../state/catalog";
import { AgentCompletions } from "../agent/AgentCompletions";
import { jsonResponse, renderStudio, runtimeFixture, workspaceFixture } from "../../test/harness";
import { fitsResultBudget, useDbTabs } from "./DbTabs";
import { DbWorkspace } from "./DbWorkspace";
import { DbSqlEditor } from "./DbSqlEditor";

const base = "/api/studio/db";
const first = { id: "sales", name: "Sales", engine: "mysql", tls: true, credential_status: "saved" };
const second = { id: "orders", name: "Orders", engine: "oracle", tls: true, credential_status: "saved" };
const workspaces = [workspaceFixture(), workspaceFixture({ id: "w2", path: "D:\\work\\second" })];

function DbHarness({ project = false }: { project?: boolean }) {
  const [agentHost, setAgentHost] = useState<HTMLElement | null>(null);
  const [index, setIndex] = useState(0);
  const { reload } = useAgentProviders();
  return <>
    {project && <button type="button" onClick={() => setIndex(1 - index)}>Workspace 전환</button>}
    <button type="button" onClick={reload}>제공자 목록 새로 고침</button>
    <DbWorkspace workspace={project ? workspaces[index]! : null} active agentVisible agentHost={agentHost} />
    <aside ref={setAgentHost} aria-label="DB 에이전트" />
  </>;
}

async function selectSource(user: ReturnType<typeof userEvent.setup>, id = first.id) {
  const source = screen.getByRole("combobox", { name: "데이터 소스" });
  await within(source).findByRole("option", { name: "Sales · MySQL" });
  await user.selectOptions(source, id);
  return source;
}

async function selectPreviewTable(user: ReturnType<typeof userEvent.setup>) {
  const applied = screen.queryByRole("button", { name: "현재 범위 검색" });
  await user.click(applied ?? screen.getByRole("button", { name: "테이블 불러오기" }));
  await user.click(await screen.findByRole("button", { name: "ORDERS" }));
  return screen.getByRole("button", { name: "50행 미리보기" });
}

const noExports = {
  [`GET ${base}/sources/sales/export`]: null,
  [`GET ${base}/sources/orders/export`]: null,
  [`GET ${base}/sources/orders`]: { ...second, username: "reader" },
  [`POST ${base}/catalog`]: { names: [], truncated: false },
  [`GET ${base}/sources/updated/export`]: null,
};

const previewRoutes = {
  ...noExports,
  [`GET ${base}/sources`]: [first, second],
  [`POST ${base}/schema`]: ({ body }: { body: { source_id: string; table?: string } }) => ({
    engine: body.source_id === first.id ? "mysql" : "oracle",
    tables: body.table ? [] : ["ORDERS"], columns: [], truncated: false,
  }),
  [`POST ${base}/execute`]: { columns: ["amount"], rows: [["42"]], truncated: false },
};

describe("DB Studio", () => {
  it.each([
    ["stream", "current"], ["stream", "changed"],
    ["recovered", "current"], ["recovered", "changed"],
  ])("opens and dismisses a %s completion with the %s data source", async (mode, scope) => {
    const user = userEvent.setup();
    const path = "/db-agent/w1/codex/api/sessions";
    let reveals = 0;
    let requestId: string | undefined;
    renderStudio(<AgentCompletions reveal={studio => { if (studio === "db") reveals++; }}>
      <DbHarness project />
    </AgentCompletions>, { routes: {
      ...previewRoutes,
      "GET /api/studio/agent/providers": {
        providers: [{ id: "codex", label: "Codex", kind: "codex", available: true }], config_path: "",
      },
      "GET /api/studio/agent/models/codex": runtimeFixture("codex", "gpt-6.2-sol"),
      [`POST ${path}`]: { id: "s1" },
      [`POST ${path}/s1/messages`]: ({ body }: { body: { client_request_id: string } }) => {
        requestId = body.client_request_id;
        const events = mode === "recovered" ? [] : [
          { type: "run_started", run_id: "r1", session_id: "s1" },
          { type: "run_completed", run_id: "r1" },
        ];
        return new Response(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(""),
          { headers: { "Content-Type": "text/event-stream" } });
      },
      [`GET ${path}/s1/run`]: () => ({ run: { client_request_id: requestId, run_id: "r1",
        status: "finished", terminal: { type: "run_completed", run_id: "r1" } } }),
      [`GET ${path}/s1`]: { id: "s1", messages: [{ id: "u", role: "user", content: "이전 요청" }] },
    } });
    const source = await selectSource(user);
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "요청{Enter}");
    const open = await screen.findByRole("button", { name: /DB Studio · Codex 작업 완료/ });
    if (scope === "changed") await user.selectOptions(source, second.id);
    await user.click(open);
    expect(reveals).toBe(1);
    expect(open).not.toBeInTheDocument();
    if (scope === "current") {
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(source).toHaveValue(first.id);
      return;
    }
    const record = within(await screen.findByRole("dialog", { name: "DB Studio · 대화 기록" }));
    expect(await within(record.getByRole("log")).findByText("이전 요청")).toBeVisible();
    expect(record.queryByRole("textbox")).toBeNull();
    expect(source).toHaveValue(second.id);
    expect(screen.queryByRole("button", { name: /DB Studio · Codex 작업 완료/ })).toBeNull();
  });

  it("requests sources once in StrictMode and disambiguates duplicate names", async () => {
    const { calls } = renderStudio(<DbHarness />, { reactStrictMode: true, routes: {
      [`GET ${base}/sources`]: [first, { ...first, id: "backup" }, second],
    } });
    expect(await screen.findByRole("option", { name: "Sales · MySQL · sales" })).toBeVisible();
    expect(screen.getByRole("option", { name: "Sales · MySQL · backup" })).toBeVisible();
    expect(calls.filter(({ path }) => path === `${base}/sources`)).toHaveLength(1);
  });

  it("distinguishes list errors from empty sources and retries", async () => {
    const user = userEvent.setup();
    let fail = true;
    renderStudio(<DbHarness />, { routes: {
      [`GET ${base}/sources`]: () => fail ? jsonResponse({ error: { code: "db_error", message: "timeout" } }, 503) : [],
    } });
    expect(await screen.findByRole("alert")).toHaveTextContent("timeout");
    expect(screen.queryByText("등록된 데이터 소스 없음")).toBeNull();
    fail = false;
    await user.click(screen.getByRole("button", { name: "다시 시도" }));
    expect(await screen.findByText("등록된 데이터 소스 없음")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("focuses a new editor, restores selection, and protects non-empty tabs during keyboard navigation", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<DbHarness />, { routes: previewRoutes });
    await selectSource(user);
    const button = (name: string) => screen.getByRole("button", { name });
    const editor = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "SQL" });
    await user.type(editor(), "SELECT 10");
    fireEvent.keyDown(editor(), { key: "Enter", ctrlKey: true, isComposing: true });
    fireEvent.keyDown(editor(), { key: "Enter", ctrlKey: true, keyCode: 229 });
    expect(calls.some(({ path }) => path === `${base}/drafts`)).toBe(false);
    editor().setSelectionRange(2, 4);
    await user.click(button("새 SQL 탭"));
    expect(editor()).toHaveFocus();
    await user.click(button("SQL 2"));
    await user.keyboard("{ArrowLeft}");
    expect(button("SQL 1")).toHaveFocus();
    expect([editor().selectionStart, editor().selectionEnd]).toEqual([2, 4]);
    await user.keyboard("{Delete}");
    expect(screen.getByRole("dialog", { name: "SQL 1 닫기" })).toBeVisible();
    await user.click(button("취소"));
    await user.click(button("SQL 1"));
    await user.keyboard("{End}{Delete}");
    expect(button("SQL 1")).toHaveFocus();
    expect(editor()).toHaveValue("SELECT 10");
  });

  it("uses unqualified names only for the server-verified login schema by default", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<DbHarness />, { routes: {
      ...previewRoutes,
      [`POST ${base}/catalog`]: ({ body }: { body: { owner?: string } }) => ({
        names: body.owner ? ["ORDERS"] : ["SALES", "OTHER"], own_schema: body.owner === "SALES", truncated: false,
      }),
    } });
    await selectSource(user, second.id);
    for (const owner of ["SALES", "OTHER"]) {
      await user.click(await screen.findByRole("button", { name: owner + " 펼치기" }));
      await screen.findByRole("checkbox", { name: owner + ".ORDERS" });
    }
    await user.click(screen.getByRole("button", { name: "ORDERS" }));
    expect(calls.find((call) => call.path.endsWith("/schema"))?.body).toEqual({ source_id: second.id, table: "ORDERS" });
  });

  it("loads Oracle owners lazily and persists whole schemas and individual tables across searches", async () => {
    const user = userEvent.setup();
    const details = { name: "Orders", engine: "oracle", host: "db.example", port: 1621, database: "orders",
      tls: false, username: "reader" };
    const path = `${base}/sources/orders`;
    const { calls } = renderStudio(<DbHarness />, { routes: {
      ...previewRoutes,
      [`GET ${base}/sources/updated`]: { ...details, oracle_scope: [{ owner: "SALES", tables: ["ITEMS"] }] },
      [`GET ${path}`]: details,
      [`POST ${base}/catalog`]: ({ body }: { body: { owner?: string; table_search: string; offset: number } }) => ({
        names: body.owner ? ["ITEMS", "ORDERS"] : body.table_search ? ["SALES"] : body.offset ? ["HISTORY"] : ["SALES", "LOG"],
        truncated: !body.owner && !body.table_search && !body.offset,
      }),
      [`PUT ${path}`]: { ...second, id: "updated", oracle_scoped: true },
      [`POST ${base}/schema`]: { engine: "oracle", tables: ["SALES.ITEMS", "LOG.EVENTS"], columns: [{ name: "SERIAL_NO", type: "VARCHAR2" }], truncated: false },
    } });
    const picker = await selectSource(user, second.id);
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.type(screen.getByRole("textbox", { name: "SQL" }), "select 1");
    await user.click(await screen.findByRole("checkbox", { name: "LOG 전체" }));
    expect(calls.filter((call) => call.path.endsWith("/catalog"))).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "다음" }));
    await screen.findByRole("checkbox", { name: "HISTORY 전체" });
    const tree = within(screen.getByRole("region", { name: "스키마" }));
    await user.type(tree.getByLabelText("테이블 검색"), "item");
    await user.click(await tree.findByRole("button", { name: "SALES 펼치기" }));
    await user.click(await tree.findByRole("checkbox", { name: "SALES.ITEMS" }));
    expect(tree.getByLabelText("SALES 전체")).toBePartiallyChecked();
    expect(tree.getByText("스키마 전체 1개 · 개별 테이블 1개")).toBeVisible();
    await user.click(tree.getByRole("button", { name: "선택만 보기" }));
    expect(tree.getByRole("checkbox", { name: "LOG 전체" })).toBeChecked();
    expect(tree.getByRole("checkbox", { name: "SALES.ITEMS" })).toBeChecked();
    await user.click(tree.getByRole("checkbox", { name: "SALES.ITEMS" }));
    expect(tree.getByText("스키마 전체 1개 · 개별 테이블 0개")).toBeVisible();
    await user.click(tree.getByRole("button", { name: "목록으로" }));
    await user.click(await tree.findByRole("button", { name: "SALES 펼치기" }));
    expect(await tree.findByRole("checkbox", { name: "SALES.ITEMS" })).not.toBeChecked();
    await user.click(tree.getByRole("checkbox", { name: "SALES.ITEMS" }));
    await user.click(screen.getByRole("button", { name: "탐색기 접기" }));
    expect(tree.getByLabelText("SALES.ITEMS")).not.toBeVisible();
    await user.click(screen.getByRole("button", { name: "탐색기 펼치기" }));
    expect(tree.getByLabelText("SALES.ITEMS")).toBeChecked();
    expect(screen.getByRole("textbox", { name: "SQL" })).toHaveValue("select 1");
    expect(calls.some((call) => call.method === "PUT")).toBe(false);
    await user.click(tree.getByRole("button", { name: "범위 적용" }));
    await waitFor(() => expect(picker).toHaveValue("updated"));
    expect(calls.find((call) => call.method === "PUT")?.body).toEqual({ ...details, oracle_scope: [
      { owner: "LOG", tables: null }, { owner: "SALES", tables: ["ITEMS"] },
    ] });
    expect(screen.getByRole("textbox", { name: "SQL" })).toHaveValue("");
    await user.click(screen.getByRole("button", { name: "현재 범위 검색" }));
    expect(await screen.findByRole("button", { name: "SALES.ITEMS" })).toBeVisible();
    expect(calls.find((call) => call.path.endsWith("/schema"))?.body).toEqual({ source_id: "updated" });
    const updatedTree = within(screen.getByRole("region", { name: "스키마" }));
    await user.click(screen.getByRole("button", { name: "범위 선택" }));
    await user.click(await updatedTree.findByRole("button", { name: "SALES 펼치기" }));
    await user.click(await updatedTree.findByRole("button", { name: "ITEMS" }));
    expect(await updatedTree.findByRole("button", { name: "SERIAL_NO" })).toBeVisible();
    expect(updatedTree.queryByRole("button", { name: "ORDERS" })).toBeNull();
    await user.click(updatedTree.getByRole("button", { name: "SERIAL_NO" }));
    expect(updatedTree.getByRole("row", { current: true })).toHaveTextContent("SERIAL_NO");
    expect(calls.filter((call) => call.path.endsWith("/schema")).map((call) => call.body)).toEqual([
      { source_id: "updated" }, { source_id: "updated", table: "SALES.ITEMS" },
    ]);
  });

  it("retains the latest agent template for fresh validation when all tabs are occupied", () => {
    const { result } = renderHook(useDbTabs);
    for (let i = 1; i < 8; i++) act(() => result.current.open("SELECT 1"));
    const draft = { id: "one-use", source_id: first.id, sql: "SELECT 2" };
    act(() => result.current.open(draft.sql, draft));
    expect(result.current.tabs).toHaveLength(8);
    expect(result.current.tab.sql).toBe("SELECT 1");
    expect(result.current.pending?.sql).toBe("SELECT 2");
    act(() => result.current.close(2));
    act(() => result.current.openPending());
    expect(result.current.tab.sql).toBe("SELECT 2");
    expect(result.current.tab.draft).toBeNull();
    const template = "SELECT * FROM orders WHERE qty > :p1";
    const parameters = { p1: { type: "number" as const, value: "10" } };
    act(() => result.current.open(template, { ...draft, parameters, input_sql: template }));
    act(() => result.current.close(3));
    act(() => result.current.openPending());
    expect(result.current.tab).toMatchObject({ sql: template, draft: null, values: parameters });
    expect(result.current.pending).toBeNull();
  });

  it("budgets both result and plan cells across tabs", () => {
    const grid = { columns: ["note"], rows: Array.from({ length: 1000 }, () => ["x".repeat(2000)]), truncated: false };
    const large = { ...grid, plan: grid };
    expect(fitsResultBudget(Array(4).fill(large))).toBe(true);
    expect(fitsResultBudget(Array(6).fill(large))).toBe(false);
    const wide = { ...grid, rows: Array(1000).fill(Array(256).fill(null)) };
    expect(fitsResultBudget(Array(3).fill({ ...wide, plan: wide }))).toBe(false);
  });

  it("keeps the last successful result on failure and refuses a ninth tab", async () => {
    const user = userEvent.setup();
    let id = 0;
    renderStudio(<DbHarness />, { routes: {
      ...previewRoutes,
      [`POST ${base}/drafts`]: () => ({ id: String(++id), source_id: first.id, sql: "SELECT 42" }),
      [`POST ${base}/execute`]: () => id === 1 ? { columns: ["id"], rows: [["42"]], truncated: false }
        : jsonResponse({ error: { code: "db_error", message: "조회 실패" } }, 503),
    } });
    await selectSource(user);
    const button = (name: string) => screen.getByRole("button", { name });
    await user.type(screen.getByRole("textbox", { name: "SQL" }), "SELECT 42");
    for (let i = 0; i < 2; i++) {
      await user.click(button("실행 검토"));
      await user.click(await screen.findByRole("button", { name: "조회 실행" }));
    }
    expect(await screen.findByRole("alert")).toHaveTextContent("조회 실패");
    expect(screen.getByText(/이전 조회 결과를 표시/)).toBeVisible();
    expect(screen.getByRole("cell", { name: "42" })).toBeVisible();
    const add = button("새 SQL 탭");
    for (let i = 0; i < 8; i++) await user.click(add);
    expect(screen.getByRole("alert")).toHaveTextContent("최대 8개");
    expect(button("SQL 8")).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: "SQL 9" })).toBeNull();
  });

  it("keeps approved results, SQL and pending drafts in separate tabs and confirms close", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<DbHarness />, { routes: {
      ...previewRoutes,
      [`POST ${base}/drafts`]: ({ body }: { body: { sql: string } }) =>
        ({ id: body.sql, source_id: first.id, sql: body.sql }),
      [`POST ${base}/execute`]: ({ body }: { body: { draft_id: string } }) =>
        ({ columns: ["amount"], rows: [[body.draft_id.slice(7)]], truncated: false }),
    } });
    await selectSource(user);
    const button = (name: string | RegExp) => screen.getByRole("button", { name });
    const editor = () => screen.getByRole("textbox", { name: "SQL" });
    await user.type(editor(), "SELECT 10");
    await user.keyboard("{Control>}{Enter}{/Control}");
    await screen.findByRole("dialog", { name: "SQL 실행 확인" });
    expect(button("새 SQL 탭")).toBeDisabled();
    await user.click(button("취소"));
    await user.click(button("SQL 복제"));
    expect(editor()).toHaveValue("SELECT 10");
    await user.clear(editor());
    await user.type(editor(), "SELECT 20");
    await user.click(button("실행 검토"));
    await user.click(await screen.findByRole("button", { name: "조회 실행" }));
    await screen.findByRole("cell", { name: "20" });
    await user.click(button("SQL 1"));
    expect(editor()).toHaveValue("SELECT 10");
    expect(screen.queryByRole("cell")).toBeNull();
    await user.click(button("실행 검토"));
    await user.click(button("조회 실행"));
    await screen.findByRole("cell", { name: "10" });
    await user.click(button("결과 비교"));
    const comparison = screen.getByRole("dialog", { name: "결과 비교" });
    expect(comparison).toHaveTextContent("SQL 2");
    expect(comparison).toHaveTextContent("추가 1행");
    expect(comparison).toHaveTextContent("삭제 1행");
    await user.keyboard("{Escape}");
    expect(calls.filter(({ path }) => path === `${base}/drafts`)).toHaveLength(2);
    expect(calls.filter(({ path }) => path === `${base}/execute`).map(({ body }) => body)).toEqual([
      { source_id: first.id, draft_id: "SELECT 20", confirmed: true },
      { source_id: first.id, draft_id: "SELECT 10", confirmed: true },
    ]);
    await user.click(button("SQL 1 닫기"));
    await user.click(button("SQL과 결과 버리고 닫기"));
    expect(editor()).toHaveValue("SELECT 20");
    expect(screen.getByRole("cell", { name: "20" })).toBeVisible();
    await user.click(button("새 SQL 탭"));
    expect(editor()).toHaveValue("");
    expect(screen.queryByRole("cell")).toBeNull();
  });

  it("invalidates a draft on parameter changes and records only the template for its source", async () => {
    const user = userEvent.setup();
    const sql = "SELECT :serial";
    const makeDraft = ({ body }: { body: { parameters: { serial: { value: string } } } }) => ({
      id: body.parameters.serial.value, source_id: first.id, sql: `SELECT '${body.parameters.serial.value}'`, input_sql: sql,
    });
    const { calls } = renderStudio(<DbHarness />, { routes: {
      ...previewRoutes, [`POST ${base}/drafts`]: makeDraft, [`POST ${base}/export-drafts`]: makeDraft,
    } });
    const picker = await selectSource(user);
    const button = (name: string) => screen.getByRole("button", { name });
    const editor = () => screen.getByRole("textbox", { name: "SQL" });
    await user.type(editor(), sql);
    const input = screen.getByLabelText(":serial 값");
    await user.type(input, "SN1");
    await user.click(button("실행 검토"));
    expect(await screen.findByRole("dialog")).toHaveTextContent("SELECT 'SN1'");
    await user.click(button("취소"));
    await user.type(input, "2");
    await user.click(button("실행 검토"));
    expect(await screen.findByRole("dialog")).toHaveTextContent("SELECT 'SN12'");
    await user.click(button("조회 실행"));
    await screen.findByRole("cell", { name: "42" });
    expect(editor()).toHaveValue(sql);
    await user.click(button("SQL 결과 내보내기"));
    const dialog = within(await screen.findByRole("dialog"));
    await dialog.findByText("SELECT 'SN12'");
    expect(calls.find(({ path }) => path === `${base}/export-drafts`)?.body).toEqual({
      source_id: first.id, sql, parameters: { serial: { type: "text", value: "SN12" } },
    });
    await user.click(dialog.getByRole("button", { name: "취소" }));
    await user.click(button("SQL 복제"));
    expect(screen.getByLabelText(":serial 값")).toHaveValue("");
    await user.selectOptions(picker, second.id);
    expect(editor()).toHaveValue("");
    await user.click(button("SQL 이력"));
    expect(screen.getByRole("dialog")).not.toHaveTextContent(sql);
    await user.keyboard("{Escape}");
    await user.selectOptions(picker, first.id);
    await user.click(button("SQL 이력"));
    expect(screen.getByRole("dialog")).toHaveTextContent(sql);
    expect(screen.getByRole("dialog")).not.toHaveTextContent("SN12");
    await user.click(button("새 탭에서 열기"));
    expect(editor()).toHaveValue(sql);
    expect(screen.getByLabelText(":serial 값")).toHaveValue("");
    expect(calls.filter(({ path }) => path === `${base}/execute`)).toHaveLength(1);
  });

  it("asks to refresh when the export source no longer exists", async () => {
    const user = userEvent.setup();
    renderStudio(<DbHarness />, { routes: {
      ...previewRoutes,
      [`GET ${base}/sources/sales/export`]: jsonResponse({ error: { code: "not_found", message: "missing" } }, 404),
    } });
    await selectSource(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("소스 목록을 새로 고친 뒤 다시 선택하세요.");
  });

  it.each([first, second])("exports a selected year after reviewing the full $engine query", async (source) => {
    const user = userEvent.setup();
    const quote = source.engine === "mysql" ? "`" : '"';
    const select = `SELECT * FROM ${quote}ORDERS${quote}`;
    const field = `${quote}CREATED${quote}`;
    const expected = `${select} WHERE ${field} >= DATE '2024-01-01' AND ${field} < DATE '2025-01-01'`;
    const folder = "D:\\reports";
    const job = { id: "exp1", source_id: source.id, format: "jsonl", state: "running", rows: 0, bytes: 0, path: null, error: null };
    let started = false;
    const { calls } = renderStudio(<DbHarness />, { routes: {
      ...previewRoutes,
      [`POST ${base}/schema`]: { tables: ["ORDERS"], columns: [{ name: "CREATED", type: "TIMESTAMP(6)" }] },
      [`POST ${base}/export-drafts`]: ({ body }: { body: { sql: string } }) =>
        ({ id: body.sql === expected ? "year" : "all", source_id: source.id, sql: body.sql }),
      "POST /api/studio/dialogs/folder": { path: folder },
      [`POST ${base}/exports`]: () => { started = true; return job; },
      [`POST ${base}/exports/exp1/open`]: ({ body }: { body: { app: string } }) =>
        body.app === "default" ? jsonResponse({ error: { code: "unavailable", message: "기본 앱 없음" } }, 503) : null,
      [`GET ${base}/sources/${source.id}/export`]: () => !started ? null : {
        ...job, state: "completed", rows: 500001, bytes: 7654321, path: folder + "\\result.jsonl",
      },
    } });
    const picker = await selectSource(user, source.id);
    await selectPreviewTable(user);
    const open = screen.getByRole("button", { name: "테이블 내보내기" });
    await waitFor(() => expect(open).toBeEnabled());
    await user.click(open);
    const dialog = within(screen.getByRole("dialog", { name: "데이터 내보내기" }));
    expect(picker).toBeDisabled();
    expect(await dialog.findByText(select)).toBeVisible();
    const start = dialog.getByRole("button", { name: "내보내기 시작" });
    expect(start).toBeDisabled();
    await user.selectOptions(dialog.getByLabelText("내보낼 범위"), "CREATED");
    const year = dialog.getByLabelText("연도");
    await user.clear(year);
    await user.type(year, "2024");
    expect(await dialog.findByText(expected)).toBeVisible();
    await user.selectOptions(dialog.getByLabelText("파일 형식"), "jsonl");
    await user.click(dialog.getByRole("button", { name: "찾아보기…" }));
    await waitFor(() => expect(start).toBeEnabled());
    expect(started).toBe(false);
    await user.click(start);
    expect(await screen.findByText("내보내기 완료 · JSONL")).toBeVisible();
    expect(screen.getByText("500,001행 · 7,654,321바이트")).toBeVisible();
    expect(screen.getByText(folder + "\\result.jsonl")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "파일 열기" }));
    expect(await screen.findByText("기본 앱 없음")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "탐색기에서 보기" }));
    await waitFor(() => expect(screen.queryByText("기본 앱 없음")).toBeNull());
    expect(calls.filter(({ path }) => path.endsWith("/exp1/open")).map((c) => c.body)).toEqual([
      { app: "default" }, { app: "explorer" },
    ]);
    expect(calls.find(({ path }) => path === `${base}/exports`)?.body).toEqual({
      source_id: source.id, draft_id: "year", confirmed: true, folder, format: "jsonl",
    });
    expect(calls.some(({ path }) => path === `${base}/execute`)).toBe(false);
  });

  it("defaults table and SQL exports to the current Workspace and allows a different folder", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<DbHarness project />, { routes: {
      ...previewRoutes,
      "POST /api/studio/dialogs/folder": () => new Promise(() => {}),
      [`POST ${base}/export-drafts`]: { id: "full", source_id: first.id, sql: "SELECT * FROM ORDERS" },
    } });
    await selectSource(user);
    await selectPreviewTable(user);
    await user.click(screen.getByRole("button", { name: "테이블 내보내기" }));
    expect(await screen.findByLabelText("저장 폴더")).toHaveValue(workspaces[0]!.path);
    await user.click(screen.getByRole("button", { name: "찾아보기…" }));
    const picker = calls.find((call) => call.path === "/api/studio/dialogs/folder");
    expect(picker?.signal?.aborted).toBe(false);
    await user.click(screen.getByRole("button", { name: "취소" }));
    expect(picker?.signal?.aborted).toBe(true);
    await user.click(screen.getByRole("button", { name: "Workspace 전환" }));
    await user.type(screen.getByRole("textbox", { name: "SQL" }), "SELECT * FROM ORDERS");
    await user.click(screen.getByRole("button", { name: "SQL 결과 내보내기" }));
    const folder = await screen.findByLabelText("저장 폴더");
    expect(folder).toHaveValue(workspaces[1]!.path);
    await user.clear(folder);
    await user.type(folder, "D:\\reports");
    expect(folder).toHaveValue("D:\\reports");
  });

  it("retains the input after grid review and cancels a background SQL export", async () => {
    const user = userEvent.setup();
    const sql = "SELECT * FROM orders LIMIT 50000";
    const job = { id: "session", source_id: first.id, format: "csv", state: "running", rows: 5, bytes: 40, path: null, error: null };
    let latest: typeof job | null = null;
    const { calls } = renderStudio(<DbHarness />, { routes: {
      ...previewRoutes,
      [`POST ${base}/drafts`]: { id: "grid", source_id: first.id, sql: "SELECT * FROM orders LIMIT 1001", input_sql: sql },
      [`POST ${base}/export-drafts`]: { id: "full", source_id: first.id, sql },
      [`POST ${base}/exports`]: () => (latest = job),
      [`GET ${base}/sources/sales/export`]: () => latest,
      [`POST ${base}/exports/session/cancel`]: () => (latest = { ...job, state: "cancelled" }),
    } });
    await selectSource(user);
    const editor = screen.getByRole("textbox", { name: "SQL" });
    await user.type(editor, sql);
    await user.click(screen.getByRole("button", { name: "실행 검토" }));
    await user.click(await screen.findByRole("button", { name: "조회 실행" }));
    await screen.findByRole("cell", { name: "42" });
    expect(editor).toHaveValue(sql);
    await user.click(screen.getByRole("button", { name: "SQL 결과 내보내기" }));
    await user.type(await screen.findByLabelText("저장 폴더"), "D:\\reports");
    expect(calls.find(({ path }) => path === `${base}/export-drafts`)?.body).toEqual({ source_id: first.id, sql });
    await user.click(screen.getByRole("button", { name: "내보내기 시작" }));
    await user.click(await screen.findByRole("button", { name: "내보내기 취소" }));
    expect(await screen.findByText("내보내기 취소됨 · CSV")).toBeVisible();
    expect(screen.queryByRole("button", { name: "파일 열기" })).toBeNull();
    expect(screen.getByRole("cell", { name: "42" })).toBeVisible();
  });

  it("tests registered source edits without saving and replaces the selected source only after success", async () => {
    const user = userEvent.setup();
    const details = { name: "Orders", engine: "oracle", host: "db.example", port: 1621, database: "orders",
      oracle_sid: true, tls: false, username: "reader" };
    const path = `${base}/sources/orders`;
    let attempts = 0;
    const { calls } = renderStudio(<DbHarness />, { routes: {
      [`GET ${base}/sources`]: [first, { ...second, tls: false }],
      ...noExports,
      [`GET ${path}`]: details,
      [`POST ${path}/test`]: { ok: true },
      [`PUT ${path}`]: () => ++attempts === 1
        ? jsonResponse({ error: { code: "conflict", message: "사용 중" } }, 409)
        : { ...second, id: "updated" },
    } });
    const edit = screen.getByRole("button", { name: "선택한 소스 편집" });
    expect(edit).toBeDisabled();
    expect(edit).toHaveTextContent(/^$/);
    const picker = await selectSource(user, second.id);
    const sql = screen.getByRole("textbox", { name: "SQL" });
    await user.type(sql, "select 1");
    await user.click(edit);
    expect(await screen.findByLabelText("호스트")).toHaveValue(details.host);
    expect(screen.getByLabelText("접속 방식")).toHaveValue("sid");
    expect(screen.getByLabelText("포트")).toHaveValue(1621);
    expect(screen.getByLabelText("TLS 사용")).not.toBeChecked();
    expect(screen.getByLabelText("비밀번호")).toHaveValue("");
    await user.click(screen.getByRole("button", { name: "연결 테스트" }));
    expect(await screen.findByText("연결 테스트에 성공했습니다.")).toBeVisible();
    expect(calls.find((call) => call.path === `${path}/test`)?.body).toEqual(details);
    expect(calls.some((call) => call.method === "PUT")).toBe(false);
    await user.click(screen.getByLabelText("비밀번호 없이 연결"));
    expect(screen.getByLabelText("비밀번호")).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "연결 테스트" }));
    expect(await screen.findByText("연결 테스트에 성공했습니다.")).toBeVisible();
    expect(calls.filter((call) => call.path === `${path}/test`).at(-1)?.body).toEqual({ ...details, password: "" });
    await user.click(screen.getByLabelText("비밀번호 없이 연결"));
    await user.click(screen.getByLabelText("TLS 사용"));
    await user.type(screen.getByLabelText("비밀번호"), "new-secret");
    await user.click(screen.getByRole("button", { name: "저장" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("사용 중");
    expect(picker).toHaveValue(second.id);
    expect(sql).toHaveValue("select 1");
    await user.click(screen.getByRole("button", { name: "저장" }));
    await waitFor(() => expect(picker).toHaveValue("updated"));
    expect(calls.find((call) => call.method === "PUT")?.body).toEqual({ ...details, password: "new-secret", tls: true });
    expect(within(picker).getAllByRole("option", { name: "Orders · Oracle" })).toHaveLength(1);
    expect(screen.getByRole("textbox", { name: "SQL" })).toHaveValue("");
  });

  it("keeps the Oracle SID and TCP selection after a connection timeout", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<DbHarness />, { routes: {
      [`GET ${base}/sources`]: [],
      [`POST ${base}/test`]: jsonResponse({ error: { code: "db_test_timeout", message: "Oracle 시간 초과" } }, 503),
    } });
    await user.click(await screen.findByRole("button", { name: "소스 등록" }));
    const dialog = within(screen.getByRole("dialog", { name: "데이터 소스 등록" }));
    await user.selectOptions(dialog.getByLabelText("엔진"), "oracle");
    await user.selectOptions(dialog.getByLabelText("접속 방식"), "sid");
    expect(dialog.getByLabelText("TLS 사용")).not.toBeChecked();
    expect(dialog.queryByText(/JDBC 주소에 프로토콜이 없으면 기본은 TCP/)).not.toBeInTheDocument();
    await user.clear(dialog.getByLabelText("포트"));
    await user.type(dialog.getByLabelText("포트"), "1621");
    await user.type(dialog.getByLabelText("이름"), "Orders");
    await user.type(dialog.getByLabelText("호스트"), "db.example");
    await user.type(dialog.getByRole("textbox", { name: "SID" }), "orders");
    await user.type(dialog.getByLabelText("사용자 이름"), "reader");
    await user.click(dialog.getByRole("button", { name: "연결 테스트" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("Oracle 시간 초과");
    expect(dialog.getByText(/Oracle Thin · TCP · SID · 포트 1621/)).toBeVisible();
    expect(dialog.getByText("/이름")).toBeVisible();
    expect(dialog.getByText(":이름")).toBeVisible();
    expect(dialog.getByRole("button", { name: "연결 테스트" })).toBeEnabled();
    expect(calls.find(({ path }) => path.endsWith("/test"))?.body).toMatchObject({
      engine: "oracle", database: "orders", port: 1621, oracle_sid: true, tls: false,
    });
  });

it("completes keywords and inspected table names locally while keeping literals intact", async () => {
  const user = userEvent.setup();
  const { calls } = renderStudio(<DbHarness />, { routes: previewRoutes });
  await selectSource(user);
  await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
  await screen.findByRole("button", { name: "ORDERS" });
  const sql = screen.getByRole("textbox", { name: "SQL" });
  await user.type(sql, "sel{Tab} * FROM or{Tab}");
  expect(sql).toHaveValue("SELECT * FROM `ORDERS`");
  await user.keyboard(" WHERE name = 'sel");
  expect(screen.queryByRole("listbox")).toBeNull();
  expect(calls.filter(({ path }) => path.endsWith("/schema"))).toHaveLength(1);
  expect(calls.some(({ path }) => path.endsWith("/execute"))).toBe(false);
});

it("completes the exact quoted Oracle owner with spaces around the separator", async () => {
  const user = userEvent.setup();
  const names = { current: { tables: ["SALES EAST.OTHER", "Sales East.ORDERS"], columns: ["ORIGINAL"] } };
  function Editor() {
    const [sql, edit] = useState('SELECT * FROM "Sales East" . ');
    return <DbSqlEditor editor={null} hidden={false} locked={false} sql={sql} engine="oracle" scoped
      names={names} onEdit={edit} onReview={() => undefined} />;
  }
  render(<Editor />);
  const sql = screen.getByRole("textbox", { name: "SQL" });
  await user.type(sql, "OR{Tab}");
  expect(sql).toHaveValue('SELECT * FROM "Sales East" . "ORDERS"');
});

it("restores selected SQL without values and only persists tabs on opt-in", async () => {
  const user = userEvent.setup();
  const tabs = { sql: ["SELECT 1", "SELECT :serial"], selected: 1 };
  const { calls } = renderStudio(<DbHarness />, { routes: {
    ...previewRoutes, [`GET ${base}/sources`]: [{ ...first, tabs, tab_generation: 1 }, second],
    [`PUT ${base}/sources/sales/tabs`]: ({ body }: { body: { tabs: unknown } }) => ({
      generation: body.tabs ? 3 : 2,
    }),
  } });
  const picker = await selectSource(user);
  const editor = () => screen.getByRole("textbox", { name: "SQL" });
  expect(editor()).toHaveValue("SELECT :serial");
  await user.type(screen.getByLabelText(":serial 값"), "secret");
  const restore = screen.getByLabelText("재시작 후 탭 복원");
  await user.click(restore);
  await user.selectOptions(picker, second.id);
  expect(editor()).toHaveValue("");
  await user.type(editor(), "SELECT 2");
  await user.selectOptions(picker, first.id);
  expect(editor()).toHaveValue("SELECT :serial");
  expect(screen.getByLabelText(":serial 값")).toHaveValue("");
  await user.click(screen.getByLabelText("재시작 후 탭 복원"));
  await screen.findByText("저장됨");
  // Even if a list response from before both writes arrives now, the latest version wins.
  await user.click(screen.getByRole("button", { name: "소스 목록 새로 고침" }));
  await user.type(editor(), " ");
  await user.selectOptions(picker, second.id);
  expect(calls.filter(({ path }) => path.endsWith("/tabs")).map(({ body }) => body)).toEqual([
    { tabs: null, generation: 1 }, { tabs, generation: 2 },
    { tabs: { ...tabs, sql: ["SELECT 1", "SELECT :serial "] }, generation: 3 },
  ]);
  expect(editor()).toHaveValue("SELECT 2");
});

it.each(["during", "after"])("keeps local SQL when refreshed %s a conflicting save", async (timing) => {
  const user = userEvent.setup();
  let version = "initial";
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => { finish = resolve; });
  const { calls } = renderStudio(<DbHarness />, { routes: {
    ...previewRoutes,
    [`GET ${base}/sources`]: () => [{
      ...first, tabs: { sql: ["SELECT 1"], selected: 0 }, tab_generation: version === "initial" ? 1 : 2,
    }, { ...second, name: version }],
    [`PUT ${base}/sources/sales/tabs`]: async () => {
      if (version === "initial") {
        await pending;
        throw new Error("conflict");
      }
      return { generation: 3 };
    },
  } });
  const picker = await selectSource(user);
  const editor = () => screen.getByRole("textbox", { name: "SQL" });
  await user.type(editor(), "2");
  await user.selectOptions(picker, second.id);
  await user.selectOptions(picker, first.id);
  if (timing === "after") {
    finish();
    await screen.findByText(/저장 변경 실패/);
  }
  version = "remote";
  await user.click(screen.getByRole("button", { name: "소스 목록 새로 고침" }));
  await within(picker).findByRole("option", { name: /remote/ });
  finish();
  const replace = await screen.findByRole("button", { name: "현재 탭으로 덮어쓰기" });
  expect(editor()).toHaveValue("SELECT 12");
  await user.type(editor(), "3");
  await user.click(replace);
  await screen.findByText("저장됨");
  expect(calls.filter(({ path }) => path.endsWith("/tabs")).map(({ body }) => body)).toEqual([
    { tabs: { sql: ["SELECT 12"], selected: 0 }, generation: 1 },
    { tabs: { sql: ["SELECT 123"], selected: 0 }, generation: 2 },
  ]);
});

it("waits for query cancellation cleanup and keeps previous rows", async () => {
  const user = userEvent.setup();
  let finish!: () => void;
  const wait = new Promise<void>((resolve) => { finish = resolve; });
  let count = 0;
  const { calls } = renderStudio(<DbHarness />, { routes: {
    ...previewRoutes,
    [`POST ${base}/drafts`]: () => ({ id: "q" + ++count, source_id: first.id, sql: "SELECT 1" }),
    [`POST ${base}/execute`]: async () => {
      if (count === 1) return { columns: ["name"], rows: [["previous"]], truncated: false };
      await wait;
      return jsonResponse({ error: { code: "db_query_cancelled", message: "조회를 취소했습니다." } }, 409);
    },
    [`POST ${base}/execute/q2/cancel`]: null,
  } });
  const picker = await selectSource(user);
  await user.type(screen.getByRole("textbox", { name: "SQL" }), "SELECT 1");
  const click = async (name: string) => user.click(await screen.findByRole("button", { name }));
  await click("실행 검토");
  await click("조회 실행");
  await screen.findByText("previous");
  await click("실행 검토");
  await click("조회 실행");
  await click("조회 취소");
  expect(picker).toBeDisabled();
  expect(calls.find(({ path }) => path.endsWith("/q2/cancel"))?.body).toEqual({ source_id: first.id });
  act(() => finish());
  expect(await screen.findByRole("alert")).toHaveTextContent("조회를 취소했습니다.");
  expect(screen.getByText("previous")).toBeVisible();
  expect(picker).toBeEnabled();
});

  it("tests and registers a TLS source with the engine port and no Workspace", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<DbHarness />, { routes: {
      [`GET ${base}/sources`]: [], [`POST ${base}/test`]: { ok: true }, [`POST ${base}/sources`]: second,
      ...noExports,
    } });
    await user.click(await screen.findByRole("button", { name: "소스 등록" }));
    const dialog = screen.getByRole("dialog", { name: "데이터 소스 등록" });
    const tls = within(dialog).getByLabelText("TLS 사용");
    expect(tls).not.toBeChecked();
    await user.selectOptions(within(dialog).getByRole("combobox", { name: "엔진" }), "oracle");
    expect(tls).not.toBeChecked();
    await user.click(tls);
    expect(within(dialog).getByText(/JDBC 주소에 프로토콜이 없으면 기본은 TCP/)).toBeVisible();
    expect(within(dialog).getByRole("spinbutton", { name: "포트" })).toHaveValue(1521);
    await user.type(within(dialog).getByRole("textbox", { name: "이름" }), "Orders");
    await user.type(within(dialog).getByRole("textbox", { name: "호스트" }), "oracle.example");
    await user.type(within(dialog).getByRole("textbox", { name: "서비스 이름" }), "orders");
    await user.type(within(dialog).getByRole("textbox", { name: "사용자 이름" }), "reporter");
    await user.type(within(dialog).getByLabelText("비밀번호"), "fixture-password");
    await user.click(within(dialog).getByRole("button", { name: "연결 테스트" }));
    expect(await within(dialog).findByText("연결 테스트에 성공했습니다.")).toBeVisible();
    await user.click(within(dialog).getByRole("button", { name: "등록" }));
    await waitFor(() => expect(screen.getByRole("combobox", { name: "데이터 소스" })).toHaveValue(second.id));
    expect(screen.getByRole("button", { name: "문서 연결" })).toBeDisabled();
    await waitFor(() => expect(calls.some(({ path }) => path === `${base}/catalog`)).toBe(true));
    const input = { name: "Orders", engine: "oracle", host: "oracle.example", port: 1521,
      database: "orders", username: "reporter", password: "fixture-password", tls: true };
    expect(calls.filter(({ path, method }) => path.startsWith(base) && method === "POST").map(({ body }) => body))
      .toEqual([input, input, { source_id: second.id, search: "", table_search: "", offset: 0 }]);
  });

  it("restores a registered source whose password needs to be entered again", async () => {
    const user = userEvent.setup();
    const path = `${base}/sources/${first.id}`;
    const { calls } = renderStudio(<DbHarness />, { routes: {
      [`GET ${base}/sources`]: [{ ...first, credential_status: "missing" }],
      ...noExports,
      [`GET ${path}`]: { name: "Sales", engine: "mysql", host: "db.example", port: 3306,
        database: "sales", username: "reader", tls: true },
      [`PUT ${path}`]: { ...first, id: "restored" },
    } });
    const picker = await selectSource(user);
    expect(screen.getByText("소스 편집에서 비밀번호를 입력하고 저장하세요.")).toBeVisible();
    expect(screen.queryByRole("textbox", { name: "SQL" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "선택한 소스 편집" }));
    await user.type(await screen.findByLabelText("비밀번호"), "fixture-password");
    expect(screen.getByLabelText("TLS 사용")).toBeChecked();
    await user.click(screen.getByRole("button", { name: "저장" }));
    expect(await screen.findByRole("textbox", { name: "SQL" })).toBeVisible();
    expect(picker).toHaveValue("restored");
    expect(calls.find(({ method }) => method === "PUT")?.body).toMatchObject({ password: "fixture-password" });
  });

  it("loads schema, validates edited SQL as a new draft, and only executes after approval", async () => {
    const user = userEvent.setup();
    let drafts = 0;
    let finish!: () => void;
    const finished = new Promise<void>((resolve) => { finish = resolve; });
    const { calls } = renderStudio(<DbHarness project />, { routes: {
      [`GET ${base}/sources`]: [first, second],
      ...noExports,
      [`POST ${base}/schema`]: ({ body }: { body: { table?: string } }) => body.table ? {
        engine: "mysql", tables: [], columns: [{ name: "amount", type: "DECIMAL" }], truncated: false,
      } : { engine: "mysql", tables: ["sales"], columns: [], truncated: false },
      [`POST ${base}/drafts`]: () => ({ id: `draft${++drafts}`, source_id: first.id, sql: `SELECT ${drafts}` }),
      [`POST ${base}/execute`]: async () => {
        await finished;
        return { columns: ["amount"], rows: [["10"], [null]], truncated: true,
          plan: { columns: ["detail"], rows: [["Table scan"]], truncated: false } };
      },
    } });
    await selectSource(user);
    await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
    await user.click(await screen.findByRole("button", { name: "sales" }));
    expect(await screen.findByRole("cell", { name: "DECIMAL" })).toBeVisible();

    const sql = screen.getByRole("textbox", { name: "SQL" });
    const review = screen.getByRole("button", { name: "실행 검토" });
    await user.type(sql, "select 1");
    await user.click(review);
    const dialog = await screen.findByRole("dialog", { name: "SQL 실행 확인" });
    expect(dialog).toHaveTextContent("Sales · MySQL");
    expect(within(dialog).getByText("SELECT 1")).toBeVisible();
    expect(calls.filter(({ path }) => path === `${base}/execute`)).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "취소" }));

    await user.clear(sql);
    await user.type(sql, "select 2");
    await user.click(review);
    const updated = await screen.findByRole("dialog", { name: "SQL 실행 확인" });
    expect(within(updated).getByText("SELECT 2")).toBeVisible();
    await user.click(within(updated).getByRole("checkbox", { name: "실행 계획도 조회" }));
    await user.click(within(updated).getByRole("button", { name: "조회 실행" }));
    expect(screen.getByRole("button", { name: "소스 등록" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "선택한 소스 편집" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Workspace 전환" }));
    expect(screen.getByText(/이전 Workspace의 연결을 유지/)).toBeVisible();
    act(() => finish());
    expect(await screen.findByRole("cell", { name: "10" })).toBeVisible();
    expect(screen.queryByText(/이전 Workspace의 연결을 유지/)).toBeNull();
    expect(screen.getByText(/일부 데이터가 잘렸습니다/)).toBeVisible();
    expect(within(screen.getByRole("region", { name: "실행 계획" })).getByText("Table scan")).toBeVisible();
    expect(calls.filter(({ path }) => path === `${base}/drafts`).map(({ body }) => body)).toEqual([
      { source_id: first.id, sql: "select 1" }, { source_id: first.id, sql: "select 2" },
    ]);
    expect(calls.filter(({ path }) => path === `${base}/execute`).map(({ body }) => body)).toEqual([
      { source_id: first.id, draft_id: "draft2", confirmed: true, include_plan: true },
    ]);
  });

  it.each([
    { source: first, label: "Sales · MySQL", sql: "SELECT * FROM `ORDERS` LIMIT 50" },
    { source: second, label: "Orders · Oracle", sql: 'SELECT * FROM "ORDERS" FETCH FIRST 50 ROWS ONLY' },
  ])("reviews the server's 50-row preview for $label before executing its draft", async ({ source, label, sql }) => {
    const user = userEvent.setup();
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    const { calls } = renderStudio(<DbHarness />, { routes: {
      ...previewRoutes,
      [`POST ${base}/execute`]: { columns: ["amount"], rows: [["42"]], truncated: true },
      [`POST ${base}/preview`]: async () => {
        await pending;
        return { id: "preview", source_id: source.id, sql };
      },
    } });
    const picker = await selectSource(user, source.id);
    const editor = screen.getByRole("textbox", { name: "SQL" });
    await user.type(editor, "select 1");
    const preview = await selectPreviewTable(user);
    await user.click(preview);
    expect(picker).toBeDisabled();
    expect(preview).toBeDisabled();
    expect(calls.find(({ path }) => path === `${base}/preview`)?.body).toEqual({ source_id: source.id, table: "ORDERS" });
    act(() => finish());
    const dialog = await screen.findByRole("dialog", { name: "SQL 실행 확인" });
    expect(dialog).toHaveTextContent(label);
    expect(within(dialog).getByText(sql)).toBeVisible();
    expect(calls.some(({ path }) => path === `${base}/execute` || path === `${base}/drafts`)).toBe(false);
    await user.click(within(dialog).getByRole("button", { name: "조회 실행" }));
    expect(await screen.findByRole("cell", { name: "42" })).toBeVisible();
    expect(screen.getByText(/ORDERS 미리보기/)).toBeVisible();
    expect(screen.getByText(/ORDERS의 ‘테이블 내보내기’/)).toBeVisible();
    expect(editor).toHaveValue("select 1");
    expect(calls.filter(({ path }) => path === `${base}/execute`).map(({ body }) => body)).toEqual([
      { source_id: source.id, draft_id: "preview", confirmed: true },
    ]);
  });

  it("keeps the previous result and editor draft when a preview is cancelled or fails", async () => {
    const user = userEvent.setup();
    let fail = false;
    const { calls } = renderStudio(<DbHarness />, { routes: {
      ...previewRoutes,
      [`POST ${base}/drafts`]: ({ body }: { body: { sql: string } }) => ({ id: body.sql, source_id: first.id, sql: body.sql }),
      [`POST ${base}/preview`]: () => fail ? jsonResponse({ error: { code: "not_found", message: "테이블 없음" } }, 404)
        : { id: "preview", source_id: first.id, sql: "SELECT * FROM `ORDERS` LIMIT 50" },
    } });
    await selectSource(user);
    const editor = screen.getByRole("textbox", { name: "SQL" });
    const review = screen.getByRole("button", { name: "실행 검토" });
    await user.type(editor, "SELECT 42");
    await user.click(review);
    await user.click(await screen.findByRole("button", { name: "조회 실행" }));
    expect(await screen.findByRole("cell", { name: "42" })).toBeVisible();
    await user.clear(editor);
    await user.type(editor, "SELECT 12");
    await user.click(review);
    await user.click(await screen.findByRole("button", { name: "취소" }));
    const preview = await selectPreviewTable(user);
    await user.click(preview);
    await user.click(await screen.findByRole("button", { name: "취소" }));
    fail = true;
    await user.click(preview);
    expect(await screen.findByRole("alert")).toHaveTextContent("테이블 없음");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(editor).toHaveValue("SELECT 12");
    expect(screen.getByRole("cell", { name: "42" })).toBeVisible();
    await user.click(review);
    expect(await screen.findByRole("dialog")).toHaveTextContent("SELECT 12");
    expect(calls.filter(({ path }) => path === `${base}/drafts`)).toHaveLength(2);
    expect(calls.filter(({ path }) => path === `${base}/execute`)).toHaveLength(1);
  });

  it.each(["mismatched", "removed"])("discards a preview when its source is %s", async (scenario) => {
    const user = userEvent.setup();
    let removed = false;
    const { calls } = renderStudio(<DbHarness />, { routes: {
      ...previewRoutes,
      [`GET ${base}/sources`]: () => removed ? [second] : [first, second],
      [`POST ${base}/preview`]: () => {
        removed = scenario === "removed";
        return { id: "stale", source_id: removed ? first.id : second.id, sql: "SELECT 50" };
      },
    } });
    const picker = await selectSource(user);
    await user.click(await selectPreviewTable(user));
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(picker).toBeEnabled();
    expect(calls.some(({ path }) => path === `${base}/execute`)).toBe(false);
  });

  it.each([
    ["run_completed", "normal"], ["run_cancelled", "normal"], ["run_failed", "normal"],
    ["run_completed", "late draft"], ["run_cancelled", "late draft"], ["run_failed", "late draft"],
    ["run_completed", "late busy status"], ["run_completed", "reversed drafts"],
  ] as const)("uses only the latest export suggestion after %s (%s)", async (outcome, timing) => {
    const user = userEvent.setup();
    const agent = "/db-agent/w1/codex/api";
    const initialSql = "SELECT * FROM orders";
    const parameters = timing === "reversed drafts" ? { p1: { type: "number", value: "1" } } : undefined;
    const sql = initialSql + (parameters ? " WHERE qty > :p1" : " WHERE qty > 1");
    const checked = initialSql + " WHERE qty > 1";
    let release!: () => void;
    const delayed = new Promise<void>((resolve) => { release = resolve; });
    const { catalog } = runtimeFixture("codex", "gpt-6.2-sol", ["gpt-6.2-sol"]);
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    const encoder = new TextEncoder();
    const send = (event: object) => act(() => stream.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`)));
    const { calls } = renderStudio(<DbHarness project />, { routes: {
      ...previewRoutes,
      "GET /api/studio/agent/providers": { providers: [
        { id: "codex", kind: "codex", label: "Codex", available: true },
      ], config_path: "" },
      "GET /api/studio/agent/models/codex": { catalog },
      [`POST ${agent}/sessions`]: { id: "s1", created_at: "2026-12-23T00:00:00Z" },
      [`POST ${agent}/sessions/s1/messages`]: () => new Response(new ReadableStream<Uint8Array>({ start: (value) => { stream = value; } }),
        { headers: { "Content-Type": "text/event-stream" } }),
      [`GET ${base}/sources/sales/export`]: async () => {
        if (timing !== "late busy status") return null;
        await delayed;
        return { id: "existing", source_id: first.id, state: "running", format: "csv", rows: 0, bytes: 0 };
      },
      [`GET ${base}/drafts/initial`]: async () => {
        if (timing === "reversed drafts") await delayed;
        return { id: "initial", source_id: first.id, sql: initialSql + " LIMIT 1001",
          input_sql: initialSql, export_format: "csv" };
      },
      [`GET ${base}/drafts/proposed`]: async () => {
        if (timing === "late draft") await delayed;
        return { id: "proposed", source_id: first.id, sql: checked + " LIMIT 1001",
          input_sql: sql, parameters, export_format: "jsonl" };
      },
      [`POST ${base}/export-drafts`]: { id: "full", source_id: first.id, sql: checked },
      [`POST ${base}/exports`]: { id: "exp", source_id: first.id, state: "running", format: "jsonl", rows: 0, bytes: 0 },
    } });
    await selectSource(user);
    await user.type(screen.getByRole("textbox", { name: "SQL" }), "SELECT 1");
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "수량이 1보다 큰 주문을 JSONL로 뽑아줘");
    await user.click(screen.getByRole("button", { name: "보내기" }));
    await waitFor(() => expect(stream).toBeDefined());
    send({ type: "run_started", run_id: "r1", session_id: "s1" });
    send({ type: "tool_call_completed", run_id: "r1", call_id: "c1", tool_name: "db_plan",
      content: JSON.stringify({ draft_id: "initial" }), is_error: false });
    if (timing === "reversed drafts") {
      await waitFor(() => expect(calls.some((c) => c.path.endsWith("/drafts/initial"))).toBe(true));
    } else await waitFor(() => expect(screen.getByRole("textbox", { name: "SQL" })).toHaveValue(initialSql));
    send({ type: "tool_call_completed", run_id: "r1", call_id: "c2", tool_name: "db_plan",
      content: JSON.stringify({ draft_id: "proposed" }), is_error: false });
    if (timing === "late draft") {
      await waitFor(() => expect(calls.some((c) => c.path.endsWith("/drafts/proposed"))).toBe(true));
    } else {
      await waitFor(() => expect(screen.getByRole("textbox", { name: "SQL" })).toHaveValue(sql));
      await act(async () => release());
      if (timing === "late busy status") await screen.findByText("내보내는 중 · CSV");
    }
    expect(calls.some((c) => c.path === `${base}/export-drafts`)).toBe(false);
    send({ type: outcome, run_id: "r1", summary: "", message: "stopped" });
    act(() => stream.close());
    if (timing === "late draft") await act(async () => release());
    if (outcome !== "run_completed" || timing === "late busy status") {
      await waitFor(() => expect(screen.getByRole("button", { name: "실행 검토" })).toBeEnabled());
      expect(screen.getByRole("textbox", { name: "SQL" })).toHaveValue(sql);
      expect(screen.queryByRole("dialog", { name: "데이터 내보내기" })).toBeNull();
      expect(calls.some((c) => c.path === `${base}/export-drafts`)).toBe(false);
      return;
    }
    const dialog = within(await screen.findByRole("dialog", { name: "데이터 내보내기" }));
    expect(await dialog.findByText(checked)).toBeVisible();
    expect(dialog.getByLabelText("파일 형식")).toHaveValue("jsonl");
    expect(dialog.getByLabelText("저장 폴더")).toHaveValue(workspaces[0]!.path);
    expect(calls.find((c) => c.path === `${base}/export-drafts`)?.body).toEqual({ source_id: first.id, sql, parameters });
    expect(calls.some((c) => c.path === `${base}/execute` || c.path === `${base}/exports`)).toBe(false);
    await user.click(dialog.getByRole("button", { name: "내보내기 시작" }));
    expect(calls.find((c) => c.path === `${base}/exports`)?.body).toEqual({
      source_id: first.id, draft_id: "full", format: "jsonl", folder: workspaces[0]!.path, confirmed: true,
    });
  });

  it("keeps the selected model, source and workspace for agent drafting and accepts only that source's draft", async () => {
    const user = userEvent.setup();
    const agent = "/db-agent/w1/codex/api";
    const sendToAgent = `${agent}/sessions/s1/messages`;
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    const encoder = new TextEncoder();
    const send = (event: object) => act(() => stream.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`)));
    const { catalog } = runtimeFixture("codex", "gpt-6.2-sol", ["gpt-6.2-sol", "codex-alt"]);
    let providerAvailable = true;
    window.localStorage.setItem("ssd-studio.run-options.db.codex", JSON.stringify({ model: "codex-alt" }));
    const { calls } = renderStudio(<DbHarness project />, { routes: {
      [`GET ${base}/sources`]: [first, second],
      ...noExports,
      "GET /api/studio/projects/p1/workspaces/w1/files": { entries: [
        { name: "schema.md", path: "schema.md", kind: "file" }, { name: "raw.csv", path: "raw.csv", kind: "file" },
      ], truncated: false },
      "GET /api/studio/agent/providers": () => ({ providers: providerAvailable ? [
        { id: "codex", kind: "codex", label: "Codex", available: true },
        { id: "local", kind: "local", label: "Local", available: true },
      ] : [], config_path: "" }),
      "GET /api/studio/agent/models/codex": { catalog },
      "GET /api/studio/agent/models/local": { catalog: null },
      [`POST ${agent}/sessions`]: { id: "s1", created_at: "2026-12-23T00:00:00Z" },
      [`POST ${sendToAgent}`]: () => new Response(new ReadableStream<Uint8Array>({ start: (value) => { stream = value; } }),
        { headers: { "Content-Type": "text/event-stream" } }),
      [`GET ${base}/drafts/wrong`]: { id: "wrong", source_id: second.id, sql: "SELECT 7" },
      [`GET ${base}/drafts/proposed`]: { id: "proposed", source_id: first.id, sql: "SELECT 9" },
    } });
    const source = await selectSource(user);
    await user.click(screen.getByRole("button", { name: "문서 연결" }));
    const documents = screen.getByRole("dialog", { name: "Markdown 문서 연결" });
    expect(within(documents).queryByText("raw.csv")).toBeNull();
    await user.click(await within(documents).findByRole("button", { name: "schema.md" }));
    await user.click(within(documents).getByRole("button", { name: "완료" }));
    const sidebar = within(screen.getByRole("complementary", { name: "DB 에이전트" }));
    const chip = await sidebar.findByRole("button", { name: /^Codex/ });
    expect(chip).toHaveTextContent("Codex");
    await user.type(sidebar.getByRole("textbox", { name: "메시지 입력" }), "Draft a query");
    await user.click(chip);
    const picker = () => within(sidebar.getByRole("dialog", { name: "모델 설정" }));
    expect(sidebar.getByRole("dialog", { name: "모델 설정" }).closest(".alc-panel")).toContainElement(chip);
    await user.click(picker().getByRole("tab", { name: "Local LLM" }));
    expect(picker().getByRole("tab", { name: "Local LLM" })).toHaveFocus();
    expect(sidebar.getByRole("textbox", { name: "메시지 입력" })).toHaveValue("Draft a query");
    await user.click(picker().getByRole("tab", { name: "Codex" }));
    expect(picker().getByRole("tab", { name: "Codex" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(sidebar.getByRole("textbox", { name: "메시지 입력" })).toHaveValue("Draft a query");
    await user.click(screen.getByRole("button", { name: "보내기" }));
    await waitFor(() => expect(calls.find(({ path }) => path === sendToAgent)?.body).toMatchObject({
      options: { model: "codex-alt" }, client_context: { db_source_id: first.id, db_markdown: ["schema.md"] },
    }));
    expect(source).toBeDisabled();
    expect(screen.getByRole("button", { name: "소스 등록" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "schema.md 연결 해제" })).toBeDisabled();
    providerAvailable = false;
    await user.click(screen.getByRole("button", { name: "제공자 목록 새로 고침" }));
    await waitFor(() => expect(calls.filter(({ path }) => path === "/api/studio/agent/providers").length).toBeGreaterThan(1));
    expect(sidebar.getByRole("textbox", { name: "메시지 입력" })).toBeVisible();
    send({ type: "run_started", run_id: "r1", session_id: "s1" });
    send({ type: "tool_call_completed", run_id: "r1", call_id: "names", tool_name: "db_plan",
      content: JSON.stringify({ column_names: [{ table: "MFG", column: "DEVICE_SN" }], truncated: false }), is_error: false });
    await user.click(await screen.findByText(/에이전트 열 후보/));
    expect(screen.getByRole("button", { name: "MFG · DEVICE_SN" })).toBeDisabled();
    send({ type: "tool_call_completed", run_id: "r1", call_id: "c1", tool_name: "db_plan",
      content: JSON.stringify({ draft_id: "wrong" }), is_error: false });
    expect(await screen.findByRole("alert")).toHaveTextContent("선택한 소스의 SQL 초안을 찾을 수 없습니다.");
    expect(screen.getByRole("textbox", { name: "SQL" })).toHaveValue("");
    send({ type: "tool_call_completed", run_id: "r1", call_id: "c2", tool_name: "mcp__host__db_plan",
      content: JSON.stringify({ draft_id: "proposed" }), is_error: false });
    await waitFor(() => expect(screen.getByRole("textbox", { name: "SQL" })).toHaveValue("SELECT 9"));
    expect(calls.some(({ path }) => path === `${base}/execute`)).toBe(false);
    await user.click(screen.getByRole("button", { name: "Workspace 전환" }));
    expect(screen.getByText(/이전 Workspace의 연결을 유지/)).toBeVisible();
    send({ type: "run_completed", run_id: "r1", summary: "" });
    act(() => stream.close());
    await waitFor(() => expect(source).toBeEnabled());
    expect(screen.getByRole("textbox", { name: "SQL" })).toHaveValue("SELECT 9");
    expect(sidebar.getByText("사용할 수 있는 Provider가 없습니다")).toBeVisible();
    expect(screen.queryByText(/에이전트 열 후보/)).toBeNull();
    expect(screen.queryByRole("button", { name: "schema.md 연결 해제" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Workspace 전환" }));
    expect(screen.getByRole("button", { name: "schema.md 연결 해제" })).toBeEnabled();
  });
});
