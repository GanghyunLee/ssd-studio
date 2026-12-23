import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { useAgentProviders } from "../../state/catalog";
import { renderStudio, workspaceFixture } from "../../test/harness";
import { DbWorkspace } from "./DbWorkspace";

const base = "/api/studio/db";
const first = { id: "sales", name: "Sales", engine: "mysql", tls: true };
const second = { id: "orders", name: "Orders", engine: "oracle", tls: true };
const workspaces = [workspaceFixture(), workspaceFixture({ id: "w2" })];

function DbHarness({ project = false }: { project?: boolean }) {
  const [agentHost, setAgentHost] = useState<HTMLElement | null>(null);
  const [index, setIndex] = useState(0);
  const { reload } = useAgentProviders();
  return <>
    {project && <button type="button" onClick={() => setIndex(1 - index)}>Workspace 전환</button>}
    <button type="button" onClick={reload}>제공자 목록 새로 고침</button>
    <DbWorkspace workspace={project ? workspaces[index]! : null} active agentVisible agentHost={agentHost} />
    <aside ref={setAgentHost} />
  </>;
}

async function selectSource(user: ReturnType<typeof userEvent.setup>) {
  const source = screen.getByRole("combobox", { name: "데이터 소스" });
  await within(source).findByRole("option", { name: "Sales · MySQL" });
  await user.selectOptions(source, first.id);
  return source;
}

describe("DB Studio", () => {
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
      ] : [], config_path: "" }),
      [`GET ${agent}/runtime`]: { catalog },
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
    await user.selectOptions(screen.getByRole("combobox", { name: "에이전트 제공자" }), "codex");
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "Draft a query");
    await user.click(screen.getByRole("button", { name: "보내기" }));
    await waitFor(() => expect(calls.find(({ path }) => path === sendToAgent)?.body).toMatchObject({
      options: { model: "gpt-6.2-sol" }, client_context: { db_source_id: first.id, db_markdown: ["schema.md"] },
    }));
    expect(source).toBeDisabled();
    expect(screen.getByRole("button", { name: "schema.md 연결 해제" })).toBeDisabled();
    providerAvailable = false;
    await user.click(screen.getByRole("button", { name: "제공자 목록 새로 고침" }));
    await waitFor(() => expect(calls.filter(({ path }) => path === "/api/studio/agent/providers").length).toBeGreaterThan(1));
    expect(screen.getByRole("combobox", { name: "에이전트 제공자" })).toHaveValue("codex");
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
    expect(screen.getByRole("combobox", { name: "에이전트 제공자" })).toHaveValue("");
    expect(screen.queryByRole("button", { name: "schema.md 연결 해제" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Workspace 전환" }));
    expect(screen.getByRole("button", { name: "schema.md 연결 해제" })).toBeEnabled();
  });
});
