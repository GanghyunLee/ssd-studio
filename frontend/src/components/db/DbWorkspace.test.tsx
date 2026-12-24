import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { useAgentProviders } from "../../state/catalog";
import { jsonResponse, renderStudio, workspaceFixture } from "../../test/harness";
import { DbWorkspace } from "./DbWorkspace";

const base = "/api/studio/db";
const first = { id: "sales", name: "Sales", engine: "mysql", tls: true, credential_status: "saved" };
const second = { id: "orders", name: "Orders", engine: "oracle", tls: true, credential_status: "saved" };
const workspaces = [workspaceFixture(), workspaceFixture({ id: "w2" })];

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
  await user.click(screen.getByRole("button", { name: "테이블 불러오기" }));
  await user.selectOptions(await screen.findByRole("combobox", { name: "테이블" }), "ORDERS");
  return screen.getByRole("button", { name: "50행 미리보기" });
}

const previewRoutes = {
  [`GET ${base}/sources`]: [first, second],
  [`POST ${base}/schema`]: ({ body }: { body: { source_id: string; table?: string } }) => ({
    engine: body.source_id === first.id ? "mysql" : "oracle",
    tables: body.table ? [] : ["ORDERS"], columns: [], truncated: false,
  }),
  [`POST ${base}/execute`]: { columns: ["amount"], rows: [["42"]], truncated: false },
};

describe("DB Studio", () => {
  it("tests registered source edits without saving and replaces the selected source only after success", async () => {
    const user = userEvent.setup();
    const details = { name: "Orders", engine: "oracle", host: "db.example", port: 1621, database: "orders",
      oracle_sid: true, tls: false, username: "reader" };
    const path = `${base}/sources/orders`;
    let attempts = 0;
    const { calls } = renderStudio(<DbHarness />, { routes: {
      [`GET ${base}/sources`]: [first, { ...second, tls: false }],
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
    expect(dialog.getByLabelText("TLS 사용")).toBeChecked();
    await user.click(dialog.getByLabelText("TLS 사용"));
    await user.clear(dialog.getByLabelText("포트"));
    await user.type(dialog.getByLabelText("포트"), "1621");
    await user.type(dialog.getByLabelText("이름"), "Orders");
    await user.type(dialog.getByLabelText("호스트"), "db.example");
    await user.type(dialog.getByRole("textbox", { name: "SID" }), "orders");
    await user.type(dialog.getByLabelText("사용자 이름"), "reader");
    await user.click(dialog.getByRole("button", { name: "연결 테스트" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("Oracle 시간 초과");
    expect(dialog.getByText(/Oracle Thin · TCP · SID · 포트 1621/)).toBeVisible();
    expect(dialog.getByRole("button", { name: "연결 테스트" })).toBeEnabled();
    expect(calls.find(({ path }) => path.endsWith("/test"))?.body).toMatchObject({
      engine: "oracle", database: "orders", port: 1621, oracle_sid: true, tls: false,
    });
  });

  it("tests and registers a TLS source with the engine port and no Workspace", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<DbHarness />, { routes: {
      [`GET ${base}/sources`]: [], [`POST ${base}/test`]: { ok: true }, [`POST ${base}/sources`]: second,
    } });
    await user.click(await screen.findByRole("button", { name: "소스 등록" }));
    const dialog = screen.getByRole("dialog", { name: "데이터 소스 등록" });
    await user.selectOptions(within(dialog).getByRole("combobox", { name: "엔진" }), "oracle");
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
    expect(calls.filter(({ path, method }) => path.startsWith(base) && method === "POST").map(({ body }) => body))
      .toEqual(Array(2).fill({ name: "Orders", engine: "oracle", host: "oracle.example", port: 1521,
        database: "orders", username: "reporter", password: "fixture-password", tls: true }));
  });

  it("restores a registered source whose password needs to be entered again", async () => {
    const user = userEvent.setup();
    const path = `${base}/sources/${first.id}`;
    const { calls } = renderStudio(<DbHarness />, { routes: {
      [`GET ${base}/sources`]: [{ ...first, credential_status: "missing" }],
      [`GET ${path}`]: { name: "Sales", engine: "mysql", host: "db.example", port: 3306,
        database: "sales", username: "reader", tls: true },
      [`PUT ${path}`]: { ...first, id: "restored" },
    } });
    const picker = await selectSource(user);
    expect(screen.getByText("소스 편집에서 비밀번호를 입력하고 저장하세요.")).toBeVisible();
    expect(screen.queryByRole("textbox", { name: "SQL" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "선택한 소스 편집" }));
    await user.type(await screen.findByLabelText("비밀번호"), "fixture-password");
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
    await user.selectOptions(await screen.findByRole("combobox", { name: "테이블" }), "sales");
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

  it("pins the source, workspace and model for agent drafting and accepts only that source's draft", async () => {
    const user = userEvent.setup();
    const agent = "/db-agent/w1/codex/api";
    const sendToAgent = `${agent}/sessions/s1/messages`;
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    const encoder = new TextEncoder();
    const send = (event: object) => act(() => stream.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`)));
    const catalog = {
      provider: "codex", label: "Codex", auth_methods: [], permission_modes: [], efforts: [],
      models: [{ id: "gpt-6.2-sol", label: "Sol", available: true, efforts: [], supports_fast: false }],
      defaults: { model: "gpt-6.2-sol", effort: null, permission_mode: null, auth: null, fast: false, thinking: null },
    };
    let providerAvailable = true;
    window.localStorage.setItem("ssd-studio.run-options.db.codex", JSON.stringify({ model: "gpt-6.2-astra" }));
    const { calls } = renderStudio(<DbHarness project />, { routes: {
      [`GET ${base}/sources`]: [first, second],
      "GET /api/studio/projects/p1/workspaces/w1/files": { entries: [
        { name: "schema.md", path: "schema.md", kind: "file" }, { name: "raw.csv", path: "raw.csv", kind: "file" },
      ], truncated: false },
      "GET /api/studio/agent/providers": () => ({ providers: providerAvailable ? [
        { id: "codex", kind: "codex", label: "Codex", available: true },
        { id: "local", kind: "local", label: "Local", available: true },
      ] : [], config_path: "" }),
      [`GET ${agent}/runtime`]: { catalog },
      "GET /db-agent/w1/local/api/runtime": { catalog: null },
      [`GET /db-agent/w2/codex/api/runtime`]: { catalog },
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
      options: { model: "gpt-6.2-sol" }, client_context: { db_source_id: first.id, db_markdown: ["schema.md"] },
    }));
    expect(source).toBeDisabled();
    expect(screen.getByRole("button", { name: "소스 등록" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "schema.md 연결 해제" })).toBeDisabled();
    providerAvailable = false;
    await user.click(screen.getByRole("button", { name: "제공자 목록 새로 고침" }));
    await waitFor(() => expect(calls.filter(({ path }) => path === "/api/studio/agent/providers").length).toBeGreaterThan(1));
    expect(sidebar.getByRole("textbox", { name: "메시지 입력" })).toBeVisible();
    send({ type: "run_started", run_id: "r1", session_id: "s1" });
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
    expect(screen.queryByRole("button", { name: "schema.md 연결 해제" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Workspace 전환" }));
    expect(screen.getByRole("button", { name: "schema.md 연결 해제" })).toBeEnabled();
  });
});
