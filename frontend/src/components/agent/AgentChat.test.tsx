import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { RuntimeCatalog } from "@agent-loom/chat-ui";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { AgentProvider } from "../../api";
import type { AgentActivity } from "../../state/agentActivity";
import { MODEL_CHANGE_KEY } from "../../state/providerModels";
import { usePcTargets } from "../../state/selection";
import { environmentFixture, jsonResponse, projectFixture, renderStudio, runtimeFixture, terminalFixture, workspaceFixture } from "../../test/harness";
import { AgentChat, runOptionsStorageKey, WORKSPACE_RELOAD_DELAY_MS } from "./AgentChat";
import { ReviewTargetProvider } from "./reviewTarget";

const provider: AgentProvider = { id: "claude", label: "Claude", kind: "claude", available: true };
const localProvider: AgentProvider = { id: "local", label: "Local LLM", kind: "local", available: true };
const png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";

it.each([
  ["@team 로그 분석", "팀을 구성해서 새 요청 조사", "일반 요청에서 @team 언급"],
  ["에이전트 팀을 구성해서 로그 분석", "팀을 만들어서 새 요청 조사", "팀을 구성하지 말고 혼자 분석해 줘"],
  ["에이전트 팀을 만들어서 로그 분석", "Form an agent team to investigate", "\"팀을 구성해서 로그 분석\"을 번역해 주세요"],
  ["Create a team of agents to inspect logs", "@team 새 요청", "Do not form an agent team to investigate"],
])("applies team mode only to explicit requests, including queued messages (%s)", async (request, queued, ordinary) => {
  const user = userEvent.setup();
  const first = eventStream(), second = eventStream();
  const streams = [first, second];
  const { calls } = renderStudio(
    <ReviewTargetProvider onReveal={() => {}}>
      <AgentChat workspace={workspaceFixture()} provider={provider} active sessionId="live"
        onSessionChange={() => {}} activeTerminal={null} />
    </ReviewTargetProvider>,
    { routes: {
      "GET /api/studio/agent/models/claude": { catalog: null, steering: true },
      "GET /agent/w1/claude/api/sessions/live": { id: "live", messages: [] },
      "POST /agent/w1/claude/api/sessions/live/messages": () => streams.shift()!.response(),
    } },
  );
  const messages = () => calls.filter(({ path }) => path.endsWith("/messages"));
  const input = screen.getByRole("textbox", { name: "메시지 입력" });
  await waitFor(() => expect(input).toBeEnabled());
  expect(screen.queryByRole("button", { name: "팀" })).toBeNull();
  await user.type(input, request);
  fireEvent.keyDown(input, { key: "Enter", isComposing: true, keyCode: 229 });
  expect(messages()).toHaveLength(0);
  expect((input as HTMLTextAreaElement).value).toBe(request);
  await user.keyboard("{Enter}");
  await waitFor(() => expect(messages()[0]?.body).toMatchObject({
    content: request,
    client_context: { agent_team: true, max_subagents: 3 },
  }));
  act(() => first.send({ type: "run_started", run_id: "r1", session_id: "live" }));
  await user.type(input, `${queued}{Enter}`);
  const cancel = await screen.findByRole("button", { name: "1번 예약 취소" });
  expect(screen.queryByRole("button", { name: "끼어들기" })).toBeNull();
  await user.click(cancel);
  await user.type(input, `${ordinary}{Enter}`);
  await screen.findByRole("button", { name: "1번 예약 취소" });
  expect(screen.getByRole("button", { name: "끼어들기" })).toBeEnabled();
  act(() => first.send({ type: "run_completed", run_id: "r1" }));
  await waitFor(() => expect(messages()).toHaveLength(2));
  expect(messages()[1]?.body).not.toHaveProperty("client_context.agent_team");
  expect(messages()[1]?.body).toHaveProperty("client_context.max_subagents", 3);
  act(() => {
    second.send({ type: "run_started", run_id: "r2", session_id: "live" });
    second.send({ type: "run_completed", run_id: "r2" });
  });
});

it("hides Claude goal commands when PC targets prevent native commands", async () => {
  const user = userEvent.setup();
  function Panel() {
    const { setPcTargets } = usePcTargets("w1");
    return <>
      <button onClick={() => setPcTargets([{ id: "ssh:a", version: "v1" }])}>PC 선택</button>
      <AgentChat workspace={workspaceFixture()} provider={provider} active sessionId="live"
        onSessionChange={() => {}} activeTerminal={null} />
    </>;
  }
  renderStudio(<Panel />, { routes: {
    "GET /api/studio/environments": [environmentFixture({
      id: "ssh:a", kind: "ssh", location: "remote", label: "ssh:a", connection_version: "v1",
    })],
    "GET /api/studio/agent/models/claude": { catalog: null },
    "GET /agent/w1/claude/api/sessions/live": { id: "live", messages: [] },
  } });
  const input = screen.getByRole("textbox", { name: "메시지 입력" });
  await waitFor(() => expect(input).toBeEnabled());
  await user.type(input, "/");
  expect(screen.getByRole("option", { name: /goal/ })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "PC 선택" }));
  await user.click(input);
  expect(screen.getByRole("option", { name: /compact/ })).toBeVisible();
  expect(screen.queryByRole("option", { name: /goal/ })).toBeNull();
});

it("does not advertise Goal or team tools for a text-only Local model", async () => {
  const user = userEvent.setup();
  const stream = eventStream();
  const { calls } = renderStudio(
    <AgentChat workspace={workspaceFixture()} provider={localProvider} active sessionId="live"
      onSessionChange={() => {}} activeTerminal={null} />,
    { routes: {
      "GET /api/studio/agent/models/local": { catalog: reasoningCatalog(false), steering: true },
      "POST /agent/w1/local/api/sessions/live/messages": () => stream.response(),
      "GET /agent/w1/local/api/sessions/live": { id: "live", messages: [] },
    } },
  );
  await user.click(await screen.findByRole("button", { name: /qwen3:8b/ }));
  const picker = within(await screen.findByRole("dialog", { name: "모델 설정" }));
  expect(picker.queryByRole("switch", { name: "Goal" })).toBeNull();
  expect(picker.queryByRole("slider", { name: /서브에이전트/ })).toBeNull();
  expect(picker.queryByRole("switch", { name: "팀 모드" })).toBeNull();
  await user.keyboard("{Escape}");
  await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "@team 로그 분석{Enter}");
  const message = () => calls.find(({ path }) => path.endsWith("/messages"));
  await waitFor(() => expect(message()).toBeDefined());
  expect(message()?.body).not.toHaveProperty("client_context.agent_team");
  expect(message()?.body).not.toHaveProperty("client_context.max_subagents");
  act(() => {
    stream.send({ type: "run_started", run_id: "r", session_id: "live" });
    stream.send({ type: "run_completed", run_id: "r" });
  });
});

it("pauses a running Local goal without queueing another model request", async () => {
  const user = userEvent.setup();
  const stream = eventStream();
  const base = "/agent/w1/local/api/sessions/live";
  const { calls } = renderStudio(
    <AgentChat workspace={workspaceFixture()} provider={localProvider} active sessionId="live"
      onSessionChange={() => {}} activeTerminal={null} />,
    { routes: {
      "GET /api/studio/agent/models/local": { catalog: reasoningCatalog(), steering: true },
      [`GET ${base}`]: { id: "live", messages: [] },
      [`POST ${base}/messages`]: () => stream.response(),
      [`POST ${base}/runs/r/cancel`]: { cancelled: true },
      [`GET ${base}/run`]: { run: null },
    } },
  );
  const input = screen.getByRole("textbox", { name: "메시지 입력" });
  await screen.findByRole("button", { name: /qwen3:8b/ });
  await user.type(input, "/goal 로그 확인{Enter}");
  const messages = () => calls.filter(({ path }) => path === `${base}/messages`);
  await waitFor(() => expect(messages()).toHaveLength(1));
  act(() => stream.send({ type: "run_started", run_id: "r", session_id: "live" }));
  expect(await screen.findByRole("button", { name: "목표 일시 정지" })).not.toHaveTextContent("일시 정지");
  await user.type(input, "/goal pause{Enter}");
  await waitFor(() => expect(calls.some(({ path }) => path === `${base}/runs/r/cancel`)).toBe(true));
  await screen.findByRole("button", { name: "보내기" });
  expect(calls.some(({ path }) => path === `${base}/cancel`)).toBe(false);
  expect(screen.queryByRole("button", { name: "1번 예약 취소" })).toBeNull();
  expect(messages()).toHaveLength(1);
});

it("uses the Local team toggle once and ignores team text in ordinary requests", async () => {
  const user = userEvent.setup();
  const first = eventStream(), second = eventStream();
  const streams = [first, second];
  const { calls } = renderStudio(
    <ReviewTargetProvider onReveal={() => {}}>
      <AgentChat workspace={workspaceFixture()} provider={localProvider} active sessionId="live"
        onSessionChange={() => {}} activeTerminal={null} />
    </ReviewTargetProvider>,
    { routes: {
      "GET /api/studio/agent/models/local": { catalog: reasoningCatalog(), steering: true },
      "GET /agent/w1/local/api/sessions/live": { id: "live", messages: [] },
      "POST /agent/w1/local/api/sessions/live/messages": () => streams.shift()!.response(),
    } },
  );
  const messages = () => calls.filter(({ path }) => path.endsWith("/messages"));
  const input = screen.getByRole("textbox", { name: "메시지 입력" });
  const runtime = await screen.findByRole("button", { name: /qwen3:8b/ });
  await user.type(input, "초안");
  await user.click(runtime);
  const picker = within(await screen.findByRole("dialog", { name: "모델 설정" }));
  const team = picker.getByRole("switch", { name: "팀 모드" });
  await waitFor(() => expect(team).toBeEnabled());
  expect(team).not.toBeChecked();
  await user.click(picker.getByRole("switch", { name: "Goal" }));
  expect(input).toHaveValue("/goal 초안");
  await user.click(team);
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "목표 접두어 제거" }));
  expect(input).toHaveValue("초안");
  await user.clear(input);
  await user.click(screen.getByRole("button", { name: "팀 모드 끄기" }));
  expect(screen.queryByRole("button", { name: "팀 모드 끄기" })).toBeNull();
  await user.click(runtime);
  await user.click(await screen.findByRole("switch", { name: "팀 모드" }));
  await user.keyboard("{Escape}");
  await user.type(input, "로그 분석{Enter}");
  await waitFor(() => expect(messages()[0]?.body).toHaveProperty("client_context.agent_team", true));
  expect(screen.queryByRole("button", { name: "팀 모드 끄기" })).toBeNull();
  act(() => {
    first.send({ type: "run_started", run_id: "r1", session_id: "live" });
    first.send({ type: "run_completed", run_id: "r1" });
  });
  await user.type(input, "@team 다음 요청{Enter}");
  await waitFor(() => expect(messages()).toHaveLength(2));
  expect(messages()[1]?.body).not.toHaveProperty("client_context.agent_team");
  act(() => {
    second.send({ type: "run_started", run_id: "r2", session_id: "live" });
    second.send({ type: "run_completed", run_id: "r2" });
  });
});

it("blocks the previous Codex selection after another tab triggers a failed login check", async () => {
  const codex: AgentProvider = { id: "codex", label: "Codex", kind: "codex", available: true };
  let signedIn = true;
  const { calls } = renderStudio(
    <AgentChat workspace={workspaceFixture()} provider={codex} active activeTerminal={null}
      sessionId="s1" onSessionChange={() => {}} />,
    { routes: {
      "GET /api/studio/agent/providers": () => ({ providers: [codex] }),
      "GET /api/studio/agent/models/codex": () => signedIn ? runtimeFixture("codex", "gpt-6.2-sol")
        : jsonResponse({ error: { code: "unavailable", message: "로그인 필요" } }, 503),
      "GET /agent/w1/codex/api/runtime/subscription-usage": { weekly_used_percent: 0 },
      "GET /agent/w1/codex/api/sessions/s1": { id: "s1", messages: [] },
    } },
  );
  await screen.findByRole("button", { name: /gpt-6.2-sol/i });
  signedIn = false;
  fireEvent(window, new StorageEvent("storage", { key: MODEL_CHANGE_KEY }));
  await screen.findByText(/모델 설정을 불러오지 못했어요/);
  expect(screen.queryByRole("button", { name: /gpt-6.2-sol/i })).not.toBeInTheDocument();
  await userEvent.setup().type(screen.getByRole("textbox", { name: "메시지 입력" }), "test{Enter}");
  await screen.findByText(/사용할 모델을 확인/);
  expect(calls.some((call) => call.path.endsWith("/messages"))).toBe(false);
});

function screenshot() {
  return new File([Uint8Array.from(atob(png), (c) => c.charCodeAt(0))], "screen.png", { type: "image/png" });
}

/** Waits past `AgentChat`'s workspace reload delay, so a reload scheduled before now has happened. */
function pastReloadDelay(): Promise<void> {
  return act(() => new Promise<void>((resolve) => setTimeout(resolve, WORKSPACE_RELOAD_DELAY_MS + 150)));
}

/**
 * A Local LLM catalog whose model has the reasoning switch, off by default (YAML
 * `reasoning: {selectable: true, enabled: false}`, as in agent-loom's example).
 */
function reasoningCatalog(supportsGoal = true) {
  return {
    provider: "local",
    label: "Local LLM",
    auth_methods: [],
    permission_modes: [],
    models: [
      {
        id: "qwen3:8b",
        label: "qwen3:8b",
        short_label: null,
        description: "",
        available: true,
        detail: null,
        efforts: [],
        supports_fast: false,
        supports_goal: supportsGoal,
        context_window: 4096,
        thinking: false,
      },
    ],
    efforts: [],
    defaults: { model: "qwen3:8b", effort: null, permission_mode: null, auth: null, fast: false, thinking: null },
  };
}

/** An SSE response the test writes agent events into. */
function eventStream() {
  const encoder = new TextEncoder();
  let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
  });
  return {
    response: () => new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    send(event: Record<string, unknown>) {
      controller?.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
    },
  };
}

describe("AgentChat", () => {
  it.each([
    { agent: provider, tool: "Read", args: { file_path: "D:\\work\\firmware\\test.png" } },
    { agent: { id: "codex", label: "Codex", kind: "codex", available: true } as AgentProvider,
      tool: "codex_view_image", args: { path: "/D:/work/firmware/test.png" } },
    { agent: { id: "codex", label: "Codex", kind: "codex", available: true } as AgentProvider,
      tool: "codex_generate_image", args: { path: "test.png" } },
    { agent: localProvider, tool: "view_image", args: { path: "test.png" } },
  ])("shows $agent.label images from $tool and Markdown in history", async ({ agent, tool, args }) => {
    const base = "/agent/w1/" + agent.id + "/api";
    const images = "/api/studio/projects/p1/workspaces/w1/image?path=";
    renderStudio(
      <AgentChat workspace={workspaceFixture()} provider={agent} active sessionId="saved"
        onSessionChange={() => {}} activeTerminal={null} />,
      { routes: {
        [`GET /api/studio/agent/models/${agent.id}`]: { catalog: null },
        ["GET " + base + "/sessions/saved"]: {
          id: "saved", messages: [
            { id: "u", role: "user", content: "확인해 줘" },
            { id: "a", role: "assistant", content: "",
              tool_calls: [{ id: "c", name: tool, arguments: JSON.stringify(args) }] },
            { id: "t", role: "tool", tool_name: tool, tool_call_id: "c", content: "[image]", is_error: false },
            { id: "answer", role: "assistant", tool_calls: [], content: [
              "![표](./plots/chart%201.webp)", "![외부](https://example.org/file.png)",
              "![도면](<plots/도면 2.jpg>)",
              "![경로](../other.png)", "![다른 폴더](D:/work/firmware-old/file.png)",
              "`![코드](literal.png)`",
            ].join("\n") },
          ],
        },
        ["GET " + base + "/sessions/saved/run"]: { run: null },
      } },
    );
    expect(await screen.findByAltText("표")).toHaveAttribute("src", images + "plots%2Fchart+1.webp");
    expect(screen.getByAltText("도면")).toHaveAttribute("src", images + "plots%2F" + encodeURIComponent("도면") + "+2.jpg");
    const label = tool === "codex_generate_image" ? "생성한 이미지" : "확인한 이미지";
    expect(screen.getByAltText(label + " · test.png")).toHaveAttribute("src", images + "test.png");
    expect(screen.getAllByRole("button", { name: /이미지 크게 보기/ })).toHaveLength(3);
  });

  it.each(["db", "excel"])("accepts pasted images in %s chats without workspace image access", async (kind) => {
    const user = userEvent.setup();
    const base = "/" + kind + "-agent/w1/local/api";
    const stream = eventStream();
    const props = kind === "db"
      ? { db: { sourceId: "db", markdown: [], onDraft: vi.fn(), canSend: () => true } }
      : { excel: { bookId: "book", scopeId: "scope", permission: "manual" as const, onResult: vi.fn(), onAutoApprove: vi.fn() } };
    const { calls } = renderStudio(
      <AgentChat {...props} workspace={workspaceFixture()} provider={localProvider} active sessionId="live"
        onSessionChange={() => {}} activeTerminal={null} />,
      { routes: {
        "GET /api/studio/agent/models/local": { catalog: null },
        ["GET " + base + "/sessions/live"]: { id: "live", messages: [] },
        ["POST " + base + "/sessions/live/messages"]: () => stream.response(),
      } },
    );
    const input = screen.getByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.paste(input, { clipboardData: { files: [screenshot()] } });
    await screen.findByAltText("첨부 이미지 1");
    await user.click(input);
    await user.keyboard("{Enter}");
    await waitFor(() => expect(calls.find(({ path }) => path.endsWith("/messages"))?.body)
      .toMatchObject({ images: ["data:image/png;base64," + png] }));
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "live" });
      stream.send({ type: "text_delta", run_id: "r1", text: "![비공개](private.png)" });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    expect(await screen.findByText("![비공개](private.png)")).toBeVisible();
    expect(screen.queryByAltText("비공개")).toBeNull();
  });

  it.each(["db", "excel"])("keeps queued messages until %s finishes processing the previous result", async (kind) => {
    const user = userEvent.setup();
    const base = "/" + kind + "-agent/w1/local/api";
    const stream = eventStream();
    function Panel() {
      const [blocked, setBlocked] = useState(false);
      const props = kind === "db"
        ? { db: { sourceId: "db", markdown: [], onDraft: vi.fn(), canSend: () => !blocked } }
        : { excel: { bookId: "book", scopeId: "scope", permission: "manual" as const, updating: blocked, onResult: vi.fn(), onAutoApprove: vi.fn() } };
      return <>
        <button onClick={() => setBlocked(!blocked)}>Toggle processing</button>
        <AgentChat {...props} workspace={workspaceFixture()} provider={localProvider} active sessionId="live"
          onSessionChange={() => {}} activeTerminal={null} />
      </>;
    }
    const { calls } = renderStudio(<Panel />, { routes: {
      "GET /api/studio/agent/models/local": { catalog: null },
      ["GET " + base + "/sessions/live"]: { id: "live", messages: [] },
      ["POST " + base + "/sessions/live/messages"]: vi.fn(() => eventStream().response()).mockImplementationOnce(() => stream.response()),
    } });
    const sent = () => calls.filter(({ path }) => path.endsWith("/messages"));
    const input = screen.getByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(input).toBeEnabled());
    await user.type(input, "first{Enter}");
    await waitFor(() => expect(sent()).toHaveLength(1));
    act(() => stream.send({ type: "run_started", run_id: "r1", session_id: "live" }));
    await user.type(input, "next{Enter}");
    const toggle = screen.getByRole("button", { name: "Toggle processing" });
    await user.click(toggle);
    act(() => stream.send({ type: "run_completed", run_id: "r1" }));
    expect(await screen.findByRole("button", { name: "예약 재개" })).toBeDisabled();
    expect(sent()).toHaveLength(1);
    await user.click(toggle);
    await waitFor(() => expect(sent()[1]?.body).toMatchObject({ content: "next" }));
  });

  it("previews Markdown and Excel together, then sends the editable text without a bitmap", async () => {
    const user = userEvent.setup();
    const stream = eventStream();
    const base = "/agent/w1/local/api";
    const { calls } = renderStudio(
      <AgentChat workspace={workspaceFixture()} provider={localProvider} active sessionId="live"
        onSessionChange={() => {}} activeTerminal={null} />,
      { routes: {
        "GET /api/studio/agent/models/local": { catalog: null, steering: true },
        ["GET " + base + "/sessions/live"]: { id: "live", messages: [] },
        ["POST " + base + "/sessions/live/messages"]: () => stream.response(),
      } },
    );
    const input = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(input).toBeEnabled());
    await user.click(input);
    await user.paste("요약해 줘");
    expect(screen.queryByText("미리보기", { selector: "summary" })).toBeNull();
    await user.paste("\n\n## 월별 **매출**\n교체\n- 분석");
    const heading = await screen.findByRole("heading", { name: "월별 매출" });
    expect(heading.querySelector("strong")).toHaveTextContent("매출");
    const start = input.value.indexOf("교체");
    input.setSelectionRange(start, start + 2);
    const table = '항목\t수량\t비고\r\nA|B\t0\t"첫 줄\n둘째 줄"\r\n**원문**\t\t끝';
    fireEvent.paste(input, { clipboardData: {
      getData: (type: string) => type === "text/plain" ? table : "",
      files: [new File(["bitmap"], "range.png", { type: "image/png" })],
    } });
    const content = "요약해 줘\n\n## 월별 **매출**\n" + table.replaceAll("\r\n", "\n") + "\n- 분석";
    expect(input).toHaveValue(content);
    expect(input.selectionStart).toBe(content.indexOf("\n- 분석"));
    expect(await screen.findByRole("columnheader", { name: "항목" })).toBeVisible();
    expect(screen.getAllByRole("cell").map(cell => cell.textContent)).toEqual([
      "A|B", "0", "첫 줄\n둘째 줄", "**원문**", "", "끝",
    ]);
    expect(screen.queryByRole("img", { name: /첨부 이미지/ })).toBeNull();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(calls.find(({ path }) => path.endsWith("/messages"))?.body).toMatchObject({ content }));
    expect(calls.find(({ path }) => path.endsWith("/messages"))?.body).not.toHaveProperty("images");
    expect(input).toHaveValue("");
    expect(screen.queryByText("미리보기", { selector: "summary" })).toBeNull();
    expect(screen.getByRole("heading", { name: "월별 매출" })).toBeVisible();
    expect(screen.getByRole("cell", { name: "A|B" })).toBeVisible();
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "live" });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    await waitFor(() => expect(input).toBeEnabled());
  });

  it.each(["", "화면 분석"])("pastes a screenshot and copied files with caption '%s'", async (content) => {
    const user = userEvent.setup();
    const stream = eventStream();
    const base = "/agent/w1/claude/api";
    const { calls } = renderStudio(
      <AgentChat workspace={workspaceFixture()} provider={provider} active sessionId="live"
        onSessionChange={() => {}} activeTerminal={null} />,
      { routes: {
        "GET /api/studio/agent/models/claude": { catalog: null, steering: true },
        ["GET " + base + "/sessions/live"]: { id: "live", messages: [] },
        ["POST " + base + "/sessions/live/messages"]: () => stream.response(),
      } },
    );
    const input = screen.getByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(input).toBeEnabled());
    await user.click(input);
    if (content) await user.paste(content);
    const file = screenshot();
    fireEvent.paste(input, { clipboardData: { items: [{ kind: "file", getAsFile: () => file }] } });
    expect(await screen.findByAltText("첨부 이미지 1")).toHaveAttribute("src", "data:image/png;base64," + png);
    const copied = new File([file], "file.PNG");
    fireEvent.paste(input, { clipboardData: { files: [file, copied] } });
    await screen.findByAltText("첨부 이미지 3");
    fireEvent.paste(input, { clipboardData: { files: [file, file] } });
    expect(screen.getByRole("alert")).toHaveTextContent("최대 4장");
    await user.click(screen.getByRole("button", { name: "이미지 2 삭제" }));
    expect(calls.some(({ path }) => path.endsWith("/messages"))).toBe(false);
    await user.keyboard("{Enter}");
    await waitFor(() => expect(calls.find(({ path }) => path.endsWith("/messages"))?.body).toMatchObject({
      content, images: Array(2).fill("data:image/png;base64," + png),
    }));
    expect(screen.queryByRole("button", { name: "이미지 1 삭제" })).toBeNull();
    expect(screen.getAllByAltText(/첨부 이미지/)).toHaveLength(2);
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "live" });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    await waitFor(() => expect(input).toBeEnabled());
  });

  it.each(["ssd", "dev"])("only applies checked PCs to the next SSD request in %s", async (studio) => {
    const user = userEvent.setup();
    const dev = studio === "dev";
    const base = dev ? "/dev-agent/w1/local/api" : "/agent/w1/local/api";
    const stream = eventStream();
    const targets = [{ id: "ssh:a", version: "v1" }, { id: "ssh:b", version: "v2" }];
    function Panel() {
      const { setPcTargets } = usePcTargets("w1");
      return <>
        <button onClick={() => setPcTargets(targets)}>두 대 선택</button>
        <button onClick={() => setPcTargets([])}>마지막 체크 해제</button>
        <button onClick={() => setPcTargets([{ id: "ssh:a", version: "old" }])}>이전 접속 설정</button>
        <AgentChat dev={dev} workspace={workspaceFixture()} provider={localProvider} active sessionId="live"
          onSessionChange={() => {}} activeTerminal={terminalFixture()} />
      </>;
    }
    const { calls } = renderStudio(<Panel />, { routes: {
      "GET /api/studio/environments": targets.map(({ id, version }) => environmentFixture({
        id, kind: "ssh", location: "remote", label: id, connection_version: version,
      })),
      "GET /api/studio/agent/models/local": { catalog: null },
      [`GET ${base}/sessions/live`]: { id: "live", messages: [] },
      [`POST ${base}/sessions/live/messages`]: () => stream.response(),
    } });
    const input = screen.getByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(input).toBeEnabled());
    if (!dev) {
      await user.click(screen.getByRole("button", { name: "환경 그룹" }));
      await user.type(screen.getByLabelText("그룹 이름"), "기존 그룹");
      await user.click(screen.getByRole("checkbox", { name: /ssh:a/ }));
      await user.click(screen.getByRole("button", { name: "저장하고 선택" }));
    }
    await user.click(screen.getByText("마지막 체크 해제"));
    if (!dev) {
      expect(input).toBeDisabled();
      expect(screen.getByText("선택한 PC 0대 · 재선택 필요")).toBeVisible();
      await user.click(screen.getByText("이전 접속 설정"));
      expect(input).toBeDisabled();
      expect(screen.getByText("선택한 PC 1대 · 재선택 필요")).toBeVisible();
      await user.click(screen.getByRole("button", { name: "PC 선택 종료" }));
      expect(screen.getByRole("button", { name: /기존 그룹 · 1개/ })).toBeVisible();
    }
    await user.click(screen.getByText("두 대 선택"));
    expect(input).toBeEnabled();
    expect(screen.queryByText("기존 그룹 · 1개")).toBeNull();
    if (dev) expect(screen.queryByText("선택한 PC 2대")).toBeNull();
    else expect(screen.getByText("선택한 PC 2대")).toBeVisible();
    await user.type(input, "hostname{Enter}");
    const context = dev ? { active_workspace_id: "w1", active_terminal_id: "t1", max_subagents: 3 } : {
      active_workspace_id: "w1", active_terminal_id: null,
      target_group: { name: "선택한 PC", environments: targets, consoles: [] },
    };
    await waitFor(() => expect(calls.find(({ path }) => path.endsWith("/messages"))?.body)
      .toHaveProperty("client_context", context));
    act(() => stream.send({ type: "run_started", run_id: "r1", session_id: "live" }));
    if (!dev) {
      await user.type(input, "다음 작업{Enter}");
      const cancel = await screen.findByRole("button", { name: "1번 예약 취소" });
      const exit = screen.getByRole("button", { name: "PC 선택 종료" });
      expect(exit).toBeDisabled();
      await user.click(screen.getByText("마지막 체크 해제"));
      expect(screen.getByText("선택한 PC 2대")).toBeVisible();
      await user.click(cancel);
      expect(exit).toBeEnabled();
    }
    act(() => stream.send({ type: "run_completed", run_id: "r1" }));
  });

  it("locks PC selection per workspace until every chat has sent or cancelled its queue", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/local/api";
    const chats = ["a", "b"].map((id) => ({ id, stream: eventStream() }));
    function Panel() {
      const first = usePcTargets("w1");
      const other = usePcTargets("w2");
      return <>
        <button disabled={first.locked}>현재 선택</button>
        <button disabled={other.locked}>다른 선택</button>
        {chats.map(({ id }) => <AgentChat key={id} workspace={workspaceFixture()} provider={localProvider}
          active sessionId={id} onSessionChange={() => {}} activeTerminal={null} />)}
      </>;
    }
    const { calls } = renderStudio(<Panel />, { routes: {
      "GET /api/studio/agent/models/local": { catalog: null },
      ...Object.fromEntries(chats.flatMap(({ id, stream }) => [
        [`GET ${base}/sessions/${id}`, { id, messages: [] }],
        [`POST ${base}/sessions/${id}/messages`, vi.fn(() => eventStream().response())
          .mockImplementationOnce(() => stream.response())],
      ])),
    } });
    const inputs = screen.getAllByRole("textbox", { name: "메시지 입력" });
    for (const [index, { id, stream }] of chats.entries()) {
      const input = inputs[index]!;
      await waitFor(() => expect(input).toBeEnabled());
      await user.type(input, "first{Enter}");
      await waitFor(() => expect(calls.some(({ path }) => path.endsWith(`/${id}/messages`))).toBe(true));
      act(() => stream.send({ type: "run_started", run_id: id, session_id: id }));
      await user.type(input, "next{Enter}");
    }
    expect(screen.getByText("다른 선택")).toBeEnabled();
    await user.click(screen.getAllByRole("button", { name: "1번 예약 취소" })[0]!);
    expect(screen.getByText("현재 선택")).toBeDisabled();
    act(() => chats[1]!.stream.send({ type: "run_completed", run_id: "b" }));
    await waitFor(() => expect(calls.filter(({ path }) => path.endsWith("/b/messages"))).toHaveLength(2));
    expect(screen.getByText("현재 선택")).toBeEnabled();
  });

  it("selects a saved mixed group instead of the active tab and keeps other workspaces private", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/local/api";
    const stream = eventStream();
    const { calls } = renderStudio(
      <AgentChat workspace={workspaceFixture()} provider={localProvider} active sessionId="live"
        onSessionChange={() => {}} activeTerminal={terminalFixture()} />,
      { routes: {
        "GET /api/studio/environments": [
          environmentFixture(),
          environmentFixture({ id: "wsl:U", label: "Ubuntu", kind: "wsl", location: "wsl" }),
          environmentFixture({ id: "ssh:L", label: "Lab", kind: "ssh", location: "remote", connection_version: "v" }),
        ],
        "GET /api/studio/terminals": [
          terminalFixture({ id: "serial", vm_id: "vm1", title: "Linux 게스트" }),
          terminalFixture({ id: "other", vm_id: "vm2", title: "비공개", workspace_id: "w2" }),
        ],
        "GET /api/studio/agent/models/local": { catalog: null, steering: true },
        [`GET ${base}/sessions/live`]: { id: "live", messages: [] },
        [`POST ${base}/sessions/live/messages`]: () => stream.response(),
      } },
    );
    const button = screen.getByRole("button", { name: "환경 그룹" });
    await waitFor(() => expect(button).toBeEnabled());
    await user.click(button);
    expect(screen.queryByText("비공개")).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("그룹 이름"), "검증");
    expect(screen.getByRole("button", { name: "저장하고 선택" })).toBeDisabled();
    for (const name of [/Ubuntu/, /Lab/, /Linux 게스트/]) {
      await user.click(screen.getByRole("checkbox", { name }));
    }
    await user.click(screen.getByRole("button", { name: "저장하고 선택" }));
    await user.click(screen.getByRole("button", { name: "그룹 선택 해제" }));
    await user.click(screen.getByRole("button", { name: "환경 그룹" }));
    await user.click(screen.getByRole("button", { name: "검증 수정" }));
    await user.type(screen.getByLabelText("그룹 이름"), "실");
    await user.click(screen.getByRole("button", { name: "저장하고 선택" }));
    await user.click(screen.getByRole("button", { name: /검증실 · 3개/ }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: /검증실 · 3개/ }));
    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "각 환경의 hostname 확인{Enter}");
    await waitFor(() => expect(calls.find(({ path }) => path.endsWith("/messages"))?.body).toMatchObject({
      client_context: {
        active_terminal_id: null, active_workspace_id: "w1",
        target_group: { name: "검증실", environments: [{ id: "wsl:U", version: null }, { id: "ssh:L", version: "v" }],
          consoles: [{ id: "serial", vm_id: "vm1" }] },
      },
    }));
    expect(screen.getByRole("button", { name: "그룹 선택 해제" })).toBeDisabled();
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "live" });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    await waitFor(() => expect(screen.getByRole("button", { name: /검증실 · 3개/ })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: /검증실 · 3개/ }));
    await user.click(screen.getByRole("button", { name: "검증실 삭제" }));
    await user.click(screen.getByRole("button", { name: "삭제" }));
    expect(screen.queryByRole("button", { name: "그룹 선택 해제" })).not.toBeInTheDocument();
  });

  it("displays just the GatewayCLI amounts and percentage in the Claude composer", async () => {
    renderStudio(
      <AgentChat
        workspace={workspaceFixture()}
        provider={provider}
        active
        sessionId={undefined}
        onSessionChange={() => {}}
        activeTerminal={null}
      />,
      {
        routes: {
          "GET /api/studio/agent/gateway-budget": {
            used_usd: 12.34,
            limit_usd: 50,
            used_percent: 25,
          },
        },
      },
    );

    expect(await screen.findByText("$12.34/$50.00(25%)")).toBeVisible();
    expect(screen.queryByText(/게이트웨이 예산|Sonnet:/)).not.toBeInTheDocument();
  });

  it.each(["subscription", "api_key"])("shows Claude weekly use only for a subscription (%s)", async (auth) => {
    const base = `/agent/w1/${provider.id}/api`;
    const catalog = {
      ...reasoningCatalog(), provider: "claude", label: "Claude",
      auth_methods: [{ id: auth, label: auth, available: true }],
      defaults: { ...reasoningCatalog().defaults, auth },
    };
    const { calls } = renderStudio(
      <AgentChat workspace={workspaceFixture()} provider={provider} active sessionId={undefined}
        onSessionChange={() => {}} activeTerminal={null} />,
      { routes: {
        [`GET /api/studio/agent/models/${provider.id}`]: { catalog },
        [`GET ${base}/runtime/subscription-usage`]: { weekly_used_percent: 0 },
      } },
    );
    await screen.findByRole("button", { name: /qwen3:8b/ });
    if (auth === "subscription") {
      expect(await screen.findByRole("meter", { name: "주간 사용량" })).toHaveAttribute("aria-valuetext", "0%");
    } else {
      expect(screen.queryByText(/주간 사용량/)).not.toBeInTheDocument();
      expect(calls.some(({ path }) => path.endsWith("/subscription-usage"))).toBe(false);
    }
  });

  it("sends steering to the advertised runtime and restores the delivered message in history", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/local/api";
    const stream = eventStream();
    const created_at = "2026-12-21T00:00:00Z";
    const delivered = { role: "user", id: "u2", content: "**테스트**도 추가해 줘", steered: true, created_at };
    function ChatSwitcher() {
      const [sessionId, setSessionId] = useState("live");
      return (
        <>
          <button onClick={() => setSessionId("saved")}>저장된 대화</button>
          <AgentChat
            workspace={workspaceFixture()}
            provider={localProvider}
            active
            sessionId={sessionId}
            onSessionChange={() => {}}
            activeTerminal={null}
          />
        </>
      );
    }
    const { calls } = renderStudio(<ChatSwitcher />, {
      routes: {
        "GET /api/studio/agent/models/local": { catalog: null, steering: true },
        [`GET ${base}/sessions/live`]: { id: "live", created_at, messages: [] },
        [`POST ${base}/sessions/live/messages`]: () => stream.response(),
        [`POST ${base}/sessions/live/runs/r1/steer`]: () => new Response(null, { status: 204 }),
        [`GET ${base}/sessions/saved`]: {
          id: "saved", created_at,
          messages: [{ role: "user", id: "u1", content: "작업해 줘" }, delivered],
        },
      },
    });

    const composer = screen.getByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(composer).toBeEnabled());
    await user.type(composer, "작업해 줘{Enter}");
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "live" });
      stream.send({
        type: "tool_approval_requested", run_id: "r1", request_id: "a1", tool_name: "exec_command",
        details: "{}", expires_at: "2026-12-21T00:00:30Z",
      });
    });
    expect(screen.queryByRole("button", { name: "끼어들기" })).toBeNull();
    const approval = await screen.findByRole("dialog", { name: "도구 실행 승인 요청" });
    expect(approval.closest(".alc-messages")).toBeNull();
    await user.click(within(approval).getByRole("button", { name: "요청 접기" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    act(() => stream.send({
      type: "tool_approval_requested", run_id: "r1", request_id: "a2", tool_name: "terminal_run",
      details: "make test", expires_at: "2026-12-21T00:00:30Z",
    }));
    expect(await screen.findByRole("dialog", { name: "도구 실행 승인 요청" })).toHaveTextContent("make test");
    act(() => stream.send({ type: "tool_approval_resolved", run_id: "r1", request_id: "a2", resolution: "expired" }));
    await waitFor(() => expect(approval).toHaveTextContent("exec_command"));
    await user.type(composer, "원래 예약 내용{Enter}");
    const edit = screen.getByRole("button", { name: "1번 예약 수정" });
    expect(edit.nextElementSibling).toBe(screen.getByRole("button", { name: "끼어들기" }));
    await user.click(edit);
    const editor = screen.getByRole("textbox", { name: "1번 예약 내용" });
    expect(editor).toHaveValue("원래 예약 내용");
    await user.clear(editor);
    await user.type(editor, delivered.content);
    await user.click(within(editor.closest("li")!).getByRole("button", { name: "저장" }));
    const steer = screen.getByRole("button", { name: "끼어들기" });
    expect(steer.querySelector(":scope > svg:first-child[aria-hidden='true']")).not.toBeNull();
    expect(steer).toBeDisabled();
    expect(composer).toHaveValue("");
    expect(calls.some(({ path }) => path.endsWith("/steer"))).toBe(false);
    expect(screen.getByRole("button", { name: "중지" })).toBeEnabled();
    act(() => stream.send({ type: "tool_approval_resolved", run_id: "r1", request_id: "a1", resolution: "allow" }));
    const approvalRecord = await screen.findByText(/이번 호출을 허용했습니다\./);
    expect(approvalRecord).toBeVisible();
    expect(approvalRecord.closest(".alc-turn")).toHaveTextContent("작업해 줘");
    expect(screen.queryByRole("dialog", { name: "도구 실행 승인 요청" })).not.toBeInTheDocument();
    await waitFor(() => expect(steer).toBeEnabled());
    await user.click(steer);
    const call = calls.find(({ path }) => path.endsWith("/steer"));
    expect(call?.body).toEqual({ content: delivered.content, client_request_id: expect.any(String) });
    expect(calls.filter(({ path }) => path.endsWith("/messages"))).toHaveLength(1);
    const { client_request_id } = call?.body as { client_request_id: string };
    act(() => {
      stream.send({ type: "run_steered", run_id: "r1", session_id: "live", message: delivered, client_request_id });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    const message = await screen.findByText("테스트", { selector: "strong" });
    expect(message.closest("article")).toHaveAccessibleName("나");
    expect(screen.queryByText("끼어들기")).toBeNull();
    const copy = screen.getAllByRole("button", { name: "메시지 복사" })[1]!;
    await user.hover(message);
    await user.click(copy);
    expect(await navigator.clipboard.readText()).toBe(delivered.content);
    expect(copy).toHaveAccessibleName("복사됨");
    await user.click(screen.getByRole("button", { name: "저장된 대화" }));
    const restored = await screen.findByText("테스트", { selector: "strong" });
    expect(restored.closest("article")).toHaveAccessibleName("나");
    expect(screen.getAllByRole("time")).toHaveLength(1);
    expect(screen.getByRole("time")).toHaveAttribute("datetime", new Date(created_at).toISOString());
  });

  it("keeps five assignments before steering and two new ones after it, live and restored", async () => {
    const user = userEvent.setup();
    const codex: AgentProvider = { id: "codex", label: "Codex", kind: "codex", available: true };
    const base = "/agent/w1/codex/api";
    const stream = eventStream();
    const created_at = "2026-12-21T00:00:00Z";
    const followUp = { role: "user", id: "u2", content: "Claude와 Codex도 확인해 줘", steered: true, created_at };
    const workers = Array.from({ length: 7 }, (_, i) => ({
      source: "codex", id: `worker-${i}`, label: `작업 ${i + 1}`, status: "running",
    }));
    const update = (i: number, status = "running") => stream.send({
      type: "subagent_updated", run_id: "r1", subagent: { ...workers[i], status },
    });
    function ChatSwitcher() {
      const [sessionId, setSessionId] = useState("live");
      return (
        <>
          <button onClick={() => setSessionId("saved")}>다시 열기</button>
          <AgentChat workspace={workspaceFixture()} provider={codex} active sessionId={sessionId}
            onSessionChange={() => {}} activeTerminal={null} />
        </>
      );
    }
    renderStudio(<ChatSwitcher />, {
      routes: {
        "GET /api/studio/agent/models/codex": { ...runtimeFixture("codex", "gpt-6.2-sol"), steering: true },
        [`GET ${base}/runtime/subscription-usage`]: { weekly_used_percent: 0 },
        [`GET ${base}/sessions/live`]: { id: "live", created_at, messages: [] },
        [`POST ${base}/sessions/live/messages`]: () => stream.response(),
        [`GET ${base}/sessions/saved`]: {
          id: "saved", created_at,
          messages: [{ role: "user", id: "u1", content: "안정성 확인" }, followUp],
          subagents: workers.map((worker, i) => ({
            ...worker, status: "completed", turn_id: "u1", start_order: i,
            after_id: i < 5 ? null : "message:u2",
          })).reverse(),
        },
      },
    });
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(composer).toBeEnabled());
    await user.type(composer, "안정성 확인{Enter}");
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "live" });
      for (let i = 0; i < 5; i++) update(i);
      for (let i = 0; i < 4; i++) update(i, "completed");
    });
    await waitFor(() => expect(screen.getAllByText("맡기기")).toHaveLength(5));
    expect(screen.getAllByRole("img", { name: "완료" })).toHaveLength(4);
    const fifth = screen.getAllByText("맡기기")[4]!.closest("details")!;
    expect(within(fifth).getByRole("img", { name: "실행 중" })).toBeVisible();
    act(() => {
      stream.send({ type: "run_steered", run_id: "r1", session_id: "live",
        message: followUp, client_request_id: "steer-1" });
      update(5);
      update(6);
    });
    function checkOrder() {
      const input = screen.getByText(followUp.content);
      const rows = screen.getAllByText("맡기기");
      expect(rows).toHaveLength(7);
      expect(screen.queryByText(/맡기기 \d+개/)).toBeNull();
      rows.forEach((row, i) => {
        expect(row.closest("summary")).toHaveTextContent(workers[i]!.label);
        expect(row).toBeVisible();
        expect(Boolean(row.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(i < 5);
      });
    }
    await waitFor(checkOrder);
    act(() => {
      for (const i of [6, 5, 4]) update(i, "completed");
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    expect(await within(fifth).findByRole("img", { name: "완료" })).toBeVisible();
    checkOrder();
    await user.click(screen.getByRole("button", { name: "다시 열기" }));
    await waitFor(() => expect(fifth).not.toBeInTheDocument());
    await waitFor(checkOrder);
  });

  it("shows individual same-turn subagents and retains failed and stopped workers", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/claude/api";
    const stream = eventStream();
    const created_at = "2026-12-18T00:00:00Z";
    const native = { source: "claude", id: "native", label: "문서 검토", status: "running" };
    const paused = { source: "claude", id: "paused", label: "별도 검토", status: "paused" };
    const failed = { ...native, status: "failed" };
    const stopped = { ...paused, status: "stopped" };
    const local = { source: "delegation", id: "child", label: "검증 모델", status: "completed", turn_id: "u1", start_order: 0, after_id: "call:1:c1" };
    const legacy = { ...local, id: "legacy", label: "이전 검토", turn_id: undefined };
    function ChatSwitcher() {
      const [sessionId, setSessionId] = useState("live");
      return (
        <>
          <button onClick={() => setSessionId("saved")}>저장된 대화 열기</button>
          <AgentChat
            workspace={workspaceFixture()}
            provider={provider}
            active
            sessionId={sessionId}
            onSessionChange={() => {}}
            activeTerminal={null}
          />
        </>
      );
    }
    renderStudio(<ChatSwitcher />, {
      routes: {
        "GET /api/studio/agent/models/claude": { catalog: null },
        [`GET ${base}/sessions/live`]: { id: "live", created_at, messages: [] },
        [`POST ${base}/sessions/live/messages`]: () => stream.response(),
        [`GET ${base}/sessions/saved`]: {
          id: "saved", created_at,
          messages: [
            { role: "user", id: "u1", content: "검증을 맡겨 줘" },
            { role: "assistant", id: "a1", content: "", tool_calls: [
              { id: "c1", name: "first_tool", arguments: "{}" },
              { id: "c2", name: "second_tool", arguments: "{}" },
            ] },
            { role: "assistant", id: "again", content: "", tool_calls: [
              { id: "c1", name: "third_tool", arguments: "{}" },
            ] },
            { role: "assistant", id: "a2", content: "결과 정리", tool_calls: [] },
            { role: "user", id: "u2", content: "다른 작업을 해 줘" },
          ],
          subagents: [
            { ...stopped, turn_id: "u1", start_order: 2, after_id: "message:a2" },
            { ...failed, turn_id: "u1", start_order: 1, after_id: "call:1:c2" },
            { ...local, model: "local-qa", instruction: "경계값을 검증해 줘" },
            legacy,
          ],
        },
        [`GET ${base}/sessions/child`]: {
          id: "child", created_at,
          messages: [{ role: "assistant", id: "a1", content: "검증 완료", tool_calls: [] }],
        },
      },
    });

    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(composer).toBeEnabled());
    expect(screen.queryByText(/맡기기/)).not.toBeInTheDocument();
    await user.type(composer, "문서를 확인해 줘{Enter}");
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "live" });
      stream.send({ type: "subagent_updated", run_id: "r1", subagent: {
        ...native, model: "claude-haiku-5-5", instruction: "  문서를 읽고\n누락된 항목을 정리해 줘\n",
      } });
    });
    // The next child can arrive before the browser dispatches the details toggle event.
    fireEvent.click(await screen.findByText("맡기기"));
    expect(screen.getByText("claude-haiku-5-5")).toBeVisible();
    act(() => {
      stream.send({ type: "subagent_updated", run_id: "r1", subagent: paused });
    });
    await waitFor(() => expect(screen.getAllByText("맡기기")).toHaveLength(2));
    const rows = screen.getAllByText("맡기기");
    expect(rows[0]?.closest("details")).toHaveAttribute("open");
    expect(rows[1]?.closest("details")).not.toHaveAttribute("open");
    expect(rows[0]?.closest("summary")).toHaveTextContent("문서 검토");
    expect(rows[1]?.closest("summary")).toHaveTextContent("별도 검토");
    expect(rows[0]?.closest(".alc-turn")).toHaveTextContent("문서를 확인해 줘");
    expect(rows[1]?.closest(".alc-turn")).toBe(rows[0]?.closest(".alc-turn"));
    act(() => {
      stream.send({ type: "text_delta", run_id: "r1", text: "검토 중간 보고" });
      stream.send({ type: "subagent_updated", run_id: "r1", subagent: { ...native, label: null } });
    });
    const report = await screen.findByText("검토 중간 보고");
    const worker = within(rows[0]!.closest("details")!);
    expect(worker.getByText("claude-haiku-5-5")).toBeVisible();
    expect(worker.getByText(/누락된 항목/).textContent).toBe("  문서를 읽고\n누락된 항목을 정리해 줘\n");
    expect(screen.getAllByText("맡기기")[0]).toBe(rows[0]);
    expect(rows[1]!.compareDocumentPosition(report) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(composer).toBeEnabled();
    expect(screen.getByRole("button", { name: "예약" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "끼어들기" })).not.toBeInTheDocument();
    expect(within(rows[0]!.closest("summary")!).getByRole("img", { name: "실행 중" })).toBeVisible();
    expect(rows[1]?.closest("summary")).toHaveTextContent("일시 정지");
    expect(rows[1]?.closest("summary")?.querySelector(".alc-spinner")).toBeVisible();
    act(() => {
      stream.send({ type: "subagent_updated", run_id: "r1", subagent: { ...paused, status: "pending" } });
    });
    await waitFor(() => expect(rows[1]?.closest("summary")).toHaveTextContent("시작 대기"));
    expect(rows[1]?.closest("summary")?.querySelector(".alc-spinner")).toBeVisible();
    expect(screen.getByText(/별도 검토/, { selector: ".alc-tools-names" })).toBeVisible();
    act(() => {
      stream.send({ type: "subagent_updated", run_id: "r1", subagent: { ...failed, label: null } });
    });
    await waitFor(() => expect(rows[0]?.closest("summary")).toHaveTextContent("실패"));
    expect(screen.getByText(/별도 검토/, { selector: ".alc-tools-names" })).toBeVisible();
    act(() => {
      stream.send({ type: "subagent_updated", run_id: "r1", subagent: stopped });
    });
    await waitFor(() => expect(rows[1]?.closest("summary")).toHaveTextContent("중단됨"));
    act(() => {
      const codex = { source: "codex", id: "unreported", status: "running" };
      stream.send({ type: "subagent_updated", run_id: "r1", subagent: {
        ...codex, label: "/root/ui", model: "gpt-6.2-sol",
      } });
      stream.send({ type: "subagent_updated", run_id: "r1", subagent: {
        ...codex, label: null, instruction: "추가 검토 <main>\n입력 창을 확인해 줘",
      } });
      stream.send({ type: "run_completed", run_id: "r1", usage: { input_tokens: 0, output_tokens: 0 } });
    });
    expect(await screen.findByText("상태 미확인")).toBeVisible();
    expect(screen.getAllByText("맡기기")).toHaveLength(3);
    const codexRow = screen.getByText(/\/root\/ui/, { selector: ".alc-tools-names" }).closest("details")!;
    expect(codexRow.querySelector("summary")).toHaveTextContent("/root/ui");
    expect(report.compareDocumentPosition(codexRow) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await user.click(within(codexRow).getByText("맡기기"));
    expect(within(codexRow).getByText("gpt-6.2-sol")).toBeVisible();
    expect(within(codexRow).getByText(/추가 검토 <main>/)).toBeVisible();
    expect(within(codexRow).getByText("Codex 네이티브")).toBeVisible();
    expect(within(codexRow).queryByRole("button")).toBeNull();
    expect(screen.queryByText(/진행 중/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "저장된 대화 열기" }));
    const log = within(screen.getByRole("log", { name: "대화 내용" }));
    const originalTurn = (await log.findByText("검증을 맡겨 줘")).closest<HTMLElement>(".alc-turn")!;
    expect(screen.getByText("다른 작업을 해 줘").closest(".alc-turn")).not.toHaveTextContent("맡기기");
    const savedMembers = within(originalTurn).getAllByText("맡기기");
    const savedSummary = savedMembers[0]!.closest("summary")!;
    const tools = within(originalTurn).getAllByRole("button", { name: /도구 .*tool/ });
    expect(tools).toHaveLength(3);
    expect(tools[0]).toHaveTextContent("first_tool");
    expect(tools[1]).toHaveTextContent("second_tool");
    expect(tools[2]).toHaveTextContent("third_tool");
    expect(tools[0]!.compareDocumentPosition(savedSummary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(savedSummary.compareDocumentPosition(tools[1]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(savedSummary.closest("details")).not.toHaveAttribute("open");
    expect(savedSummary.closest(".alc-footer")).toBeNull();
    expect(tools[1]!.compareDocumentPosition(savedMembers[1]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(savedMembers[1]!.compareDocumentPosition(tools[2]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(savedMembers.map((member) => member.closest("summary")?.textContent)).toEqual([
      "맡기기 · 검증 모델", "맡기기 · 문서 검토실패", "맡기기 · 별도 검토중단됨",
    ]);
    const savedWorker = savedMembers[0]!.closest("summary")!;
    expect(within(savedWorker).getByRole("img", { name: "완료" })).toBeVisible();
    await user.click(savedWorker);
    expect(screen.getByText("local-qa")).toBeVisible();
    expect(screen.getByText("경계값을 검증해 줘")).toBeVisible();
    const legacyGroup = screen.getByText("이전 검토").closest("details")!;
    await user.click(within(legacyGroup).getByText("맡기기"));
    expect(within(legacyGroup).getByText("로컬 위임")).toBeVisible();
    expect(legacyGroup.querySelector(".ss-subagents__instruction")).toBeNull();
    expect(legacyGroup.closest(".alc-turn")).toBeNull();
    expect(legacyGroup.closest(".alc-messages")).not.toBeNull();
    await user.click(screen.getByRole("button", { name: "검증 모델 실행 기록 열기" }));
    const dialog = screen.getByRole("dialog", { name: "자식 실행 기록 · 검증 모델 · 완료" });
    expect(await within(dialog).findByText("검증 완료")).toBeInTheDocument();
    expect(within(dialog).queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("opens a running Studio Codex transcript and sends Local LLM permission for one message", async () => {
    const user = userEvent.setup();
    const codex: AgentProvider = { id: "codex", label: "Codex", kind: "codex", available: true };
    const base = "/agent/w1/codex/api/sessions";
    const path = `${base}/parent`;
    const first = eventStream();
    const second = eventStream();
    const created_at = "2026-12-18T00:00:00Z";
    let finished = false;
    const { calls } = renderStudio(
      <AgentChat workspace={workspaceFixture()} provider={codex} active sessionId="parent"
        onSessionChange={() => {}} activeTerminal={null} localDelegationAvailable />,
      {
        routes: {
          "GET /api/studio/agent/models/codex": runtimeFixture("codex", "gpt-6.2-sol"),
          [`GET ${path}/run`]: { run: null },
          [`GET ${path}`]: { id: "parent", created_at, messages: [] },
          [`POST ${path}/messages`]: () => (finished ? second : first).response(),
          [`GET ${base}/child`]: () => ({
            id: "child",
            created_at,
            messages: [
              { role: "user", id: "u1", content: "로그 경계 검토" },
              ...(finished ? [{ role: "assistant", id: "a1", content: "로그 경계 검토 완료", tool_calls: [] }] : []),
            ],
          }),
        },
      },
    );
    const permission = screen.getByRole("checkbox", { name: "이 메시지의 Local LLM 위임 허용" });
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(permission).toBeEnabled());
    await user.click(permission);
    await user.type(composer, "독립 검토를 시작해 줘{Enter}");
    await waitFor(() => expect(calls.find((call) => call.path === `${path}/messages`)?.body).toMatchObject({
      options: { model: "gpt-6.2-sol" },
      client_context: { allow_local_delegation: true },
      reconnect: true,
    }));
    expect(permission).not.toBeChecked();

    const child = {
      source: "codex_delegation", id: "child", label: "경계 검토", status: "running",
      model: "gpt-6.2-sol", instruction: "로그의 시작과 끝을 확인해 줘",
    };
    act(() => {
      first.send({ type: "run_started", run_id: "r1", session_id: "parent" });
      first.send({ type: "subagent_updated", run_id: "r1", subagent: child });
    });
    const activeGroup = await screen.findByText("맡기기");
    expect(activeGroup.closest(".alc-footer")).toBeNull();
    expect(activeGroup.closest(".alc-turn")).toHaveTextContent("독립 검토를 시작해 줘");
    const summary = activeGroup.closest("summary")!;
    expect(summary).not.toHaveTextContent("실행 중");
    expect(within(summary).getByRole("img", { name: "실행 중" })).toBeVisible();
    expect(summary.querySelector(".alc-spinner")).toBeInTheDocument();
    await user.click(activeGroup);
    const details = within(activeGroup.closest("details")!);
    expect(details.getByText("gpt-6.2-sol")).toBeVisible();
    expect(details.getByText("로그의 시작과 끝을 확인해 줘")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "경계 검토 실행 기록 열기" }));
    const dialog = within(screen.getByRole("dialog", { name: "자식 실행 기록 · 경계 검토" }));
    expect(await dialog.findByRole("article", { name: "나" })).toHaveTextContent("로그 경계 검토");
    expect(dialog.queryByRole("textbox")).not.toBeInTheDocument();
    act(() => {
      finished = true;
      first.send({ type: "subagent_updated", run_id: "r1", subagent: { ...child, status: "completed" } });
    });
    expect(await dialog.findByText("로그 경계 검토 완료")).toBeInTheDocument();
    await user.keyboard("{Escape}");

    const completedGroup = await screen.findByText("맡기기");
    expect(completedGroup).toBe(activeGroup);
    expect(completedGroup.closest(".alc-footer")).toBeNull();
    expect(completedGroup.closest(".alc-turn")).toHaveTextContent("독립 검토를 시작해 줘");
    expect(summary).not.toHaveTextContent("완료");
    expect(within(summary).getByRole("img", { name: "완료" })).toBeVisible();
    expect(summary.querySelector(".alc-spinner")).toBeNull();
    expect(screen.getByRole("button", { name: "중지" })).toBeEnabled();
    act(() => first.send({ type: "run_completed", run_id: "r1" }));
    await waitFor(() => expect(composer).toBeEnabled());
    await user.type(composer, "계속 검토해 줘{Enter}");
    await waitFor(() => expect(calls.filter(({ path: url }) => url === `${path}/messages`)).toHaveLength(2));
    expect(calls.filter(({ path: url }) => url === `${path}/messages`).at(1)?.body).not.toMatchObject({
      client_context: { allow_local_delegation: true },
    });
    act(() => {
      second.send({ type: "run_started", run_id: "r2", session_id: "parent" });
    });
    await waitFor(() => {
      const records = screen.getAllByText("맡기기");
      expect(records).toHaveLength(1);
      expect(records[0]?.closest(".alc-turn")).toHaveTextContent("독립 검토를 시작해 줘");
      expect(screen.getByText("계속 검토해 줘").closest(".alc-turn")).not.toHaveTextContent("맡기기");
    });
    act(() => {
      second.send({ type: "run_completed", run_id: "r2" });
    });
  });

  it.each([
    ["local", "completed"],
    ["local", "cancelled"],
    ["claude", "completed"],
    ["claude", "cancelled"],
  ] as const)("opens the local child transcript on the %s mount when the run is %s", async (kind, runStatus) => {
    const user = userEvent.setup();
    const parentProvider = kind === "local" ? localProvider : provider;
    const base = `/agent/w1/${parentProvider.id}/api`;
    const stream = eventStream();
    const created_at = "2026-12-18T00:00:00Z";
    const target = kind === "claude" ? "lab-review" : undefined;
    const args = JSON.stringify({ instruction: "Verify SMART fixture", references: ["smart.json"], target });
    const result = JSON.stringify({
      child_session_id: "child",
      child_run_id: "r2",
      run_status: runStatus,
      status: runStatus === "completed" ? "passed" : "unverifiable",
      target,
    });
    const call = { id: "c1", name: "delegate_task", arguments: args };
    // Claude's MCP handler assigns an internal call ID independently of the SDK tool-use ID.
    const resultCallId = kind === "claude" && runStatus === "cancelled" ? "host-c1" : call.id;
    let cancelled = false;
    const { calls } = renderStudio(
      <AgentChat
        workspace={workspaceFixture()}
        provider={parentProvider}
        active
        sessionId="parent"
        onSessionChange={() => {}}
        activeTerminal={null}
      />,
      {
        routes: {
          [`GET /api/studio/agent/models/${parentProvider.id}`]: { catalog: kind === "local" ? reasoningCatalog() : null },
          [`GET ${base}/sessions/parent`]: () => ({
            id: "parent",
            created_at,
            messages: cancelled ? [
              { role: "user", id: "u1", content: "Verify SMART" },
              { role: "assistant", id: "a1", content: "", tool_calls: [call] },
              { role: "tool", id: "t1", tool_call_id: resultCallId, tool_name: "delegate_task", content: result, is_error: true },
              ...(resultCallId !== call.id ? [
                { role: "tool", id: "t2", tool_call_id: call.id, tool_name: call.name, content: "Tool interrupted", is_error: true, interrupted: true },
              ] : []),
            ] : [],
          }),
          [`GET ${base}/sessions/child`]: {
            id: "child",
            created_at,
            delegation: { parent_session_id: "parent", parent_run_id: "r1", parent_call_id: resultCallId, child_run_id: "r2", target },
            messages: [
              { role: "user", id: "u2", content: "Verify SMART fixture" },
              { role: "assistant", id: "a2", content: "Child fixture transcript", tool_calls: [] },
            ],
          },
          [`POST ${base}/sessions/parent/messages`]: () => stream.response(),
          [`POST ${base}/sessions/parent/cancel`]: () => {
            cancelled = true;
            return { cancelled: true };
          },
        },
      },
    );

    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(composer).toBeEnabled());
    await user.type(composer, "Verify SMART{Enter}");
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "parent" });
      stream.send({ type: "tool_call_started", run_id: "r1", call_id: "c1", tool_name: call.name, arguments: args });
    });
    const group = await screen.findByRole("button", { name: /delegate_task/ });
    await user.click(group);
    expect(screen.queryByRole("button", { name: /자식 실행 기록/ })).not.toBeInTheDocument();
    if (runStatus === "cancelled") {
      await user.click(screen.getByRole("button", { name: /중지/ }));
      await waitFor(() => expect(calls.filter((item) => item.path === `${base}/sessions/parent`)).toHaveLength(2));
      await user.click(await screen.findByRole("button", { name: /도구 .*delegate_task/ }));
    } else {
      act(() => {
        stream.send({ type: "tool_call_completed", run_id: "r1", call_id: "c1", tool_name: call.name, content: result, is_error: false });
        stream.send({ type: "run_completed", run_id: "r1", usage: { input_tokens: 0, output_tokens: 0 } });
      });
    }
    const status = runStatus === "completed" ? "통과" : "취소됨";
    const name = ["자식 실행 기록", target, status].filter(Boolean).join(" · ");
    await user.click(await screen.findByRole("button", { name }));
    const dialog = screen.getByRole("dialog", { name });
    expect(await within(dialog).findByText("Child fixture transcript")).toBeInTheDocument();
    expect(calls.filter((item) => item.path.endsWith("/sessions/child")).map((item) => item.path))
      .toEqual([`${base}/sessions/child`]);
    expect(within(dialog).queryByRole("textbox")).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "닫기" }));
    expect(screen.queryByRole("dialog", { name })).not.toBeInTheDocument();
  });

  it("puts 고정 on a successful exec_command row of the real chat panel and opens the pin dialog", async () => {
    const user = userEvent.setup();
    const stream = eventStream();
    const base = "/agent/w1/claude/api";
    renderStudio(
      <AgentChat
        workspace={workspaceFixture()}
        provider={provider}
        active
        sessionId={undefined}
        onSessionChange={() => {}}
        activeTerminal={null}
      />,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
          "GET /api/studio/environments": [
            environmentFixture(),
            environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" }),
          ],
          "GET /api/studio/agent/models/claude": { catalog: null },
          [`GET ${base}/sessions`]: { sessions: [] },
          [`POST ${base}/sessions`]: { id: "s1", created_at: "2026-12-18T00:00:00Z" },
          [`POST ${base}/sessions/s1/messages`]: () => stream.response(),
        },
      },
    );

    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "빌드해 줘{Enter}");
    const args = { environment_id: "wsl:Ubuntu", command: "./out/smart-log -H", cwd: "/home/qa", timeout_seconds: 30 };
    // The response body buffers what is sent before chat-ui reads it.
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "s1" });
      stream.send({
        type: "tool_call_started",
        run_id: "r1",
        call_id: "c1",
        tool_name: "exec_command",
        arguments: JSON.stringify(args),
      });
      stream.send({
        type: "tool_call_started",
        run_id: "r1",
        call_id: "c2",
        tool_name: "terminal_list",
        arguments: "{}",
      });
    });

    // Rows show once the tool group is expanded; a pending call has no button yet.
    await user.click(await screen.findByRole("button", { name: /도구 2개/ }));
    expect(screen.queryByRole("button", { name: "고정" })).not.toBeInTheDocument();

    act(() => {
      stream.send({
        type: "tool_call_completed",
        run_id: "r1",
        call_id: "c1",
        tool_name: "exec_command",
        content: "exit_code: 0",
        is_error: false,
      });
      stream.send({
        type: "tool_call_completed",
        run_id: "r1",
        call_id: "c2",
        tool_name: "terminal_list",
        content: "(no terminals)",
        is_error: false,
      });
    });

    // Only the exec_command row gets the button (terminal_list is not pinnable).
    const pin = await screen.findByRole("button", { name: "고정" });
    expect(screen.getAllByRole("button", { name: "고정" })).toHaveLength(1);
    expect(pin).toHaveAttribute("title", "이 명령을 실행 파일로 등록");

    await user.click(pin);
    const dialog = screen.getByRole("dialog", { name: "에이전트 명령 고정" });
    await waitFor(() => expect(dialog).toHaveTextContent("프로젝트 firmware"));
    expect(within(dialog).getByLabelText("이름")).toHaveValue("smart-log");
    expect(within(dialog).getByRole("textbox", { name: "명령 줄" })).toHaveValue("./out/smart-log -H");
    expect(within(dialog).getByLabelText(/작업 폴더/)).toHaveValue("/home/qa");
    await waitFor(() => expect(within(dialog).getByLabelText("실행 환경")).toHaveValue("wsl:Ubuntu"));
  });

  it.each([
    { provider, tool: "mcp__host__artifact_propose", path: "out\\Release x64\\flash.exe", environment: "powershell", cwd: null },
    { provider: localProvider, tool: "artifact_propose", path: "/opt/out/Debug/flash", environment: "ssh:lab", cwd: "/opt" },
  ])("reviews and explicitly saves executable suggestions from $provider.label", async ({ provider, tool, path, environment, cwd }) => {
    const user = userEvent.setup();
    const stream = eventStream();
    const base = `/agent/w1/${provider.id}/api`;
    const registration = "/api/studio/projects/p1/artifacts";
    const payload = { name: "Flash", path, environment_id: environment, cwd };
    const content = JSON.stringify({ ...payload, kind: "artifact_proposal" });
    const { calls } = renderStudio(
      <AgentChat
        workspace={workspaceFixture()}
        provider={provider}
        active
        sessionId="s1"
        onSessionChange={() => {}}
        activeTerminal={null}
      />,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/environments": [
            environmentFixture(),
            environmentFixture({ id: "ssh:lab", kind: "ssh", location: "remote", label: "Linux lab" }),
          ],
          "GET /api/studio/ssh-hosts": [],
          [`GET /api/studio/agent/models/${provider.id}`]: { catalog: provider.kind === "local" ? reasoningCatalog() : null },
          [`GET ${base}/sessions/s1`]: { id: "s1", messages: [] },
          [`POST ${base}/sessions/s1/messages`]: () => stream.response(),
          [`POST ${registration}`]: ({ body }: { body: unknown }) => ({ id: "a1", project_id: "p1", ...(body as object) }),
        },
      },
    );
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(composer).toBeEnabled());
    await user.type(composer, "빌드 결과 등록해 줘{Enter}");
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "s1" });
      const completions = [
        ["error", tool, true],
        ["other", "terminal_read", false],
        ["proposed", tool, false],
        ["repeated", tool, false],
      ];
      for (const [id, name, isError] of completions) {
        stream.send({ type: "tool_call_started", run_id: "r1", call_id: id, tool_name: name, arguments: JSON.stringify(payload) });
        stream.send({ type: "tool_call_completed", run_id: "r1", call_id: id, tool_name: name, content, is_error: isError });
      }
      stream.send({ type: "run_completed", run_id: "r1", usage: { input_tokens: 0, output_tokens: 0 } });
    });
    const card = await screen.findByRole("article", { name: "Flash" });
    expect(screen.getAllByRole("article", { name: "Flash" })).toHaveLength(1);
    expect(card).toHaveTextContent(path);
    await user.click(within(card).getByRole("button", { name: "확인하고 등록" }));
    const dialog = screen.getByRole("dialog", { name: "실행 파일 등록 확인" });
    await waitFor(() => expect(dialog).toHaveTextContent("프로젝트 firmware"));
    expect(within(dialog).getByRole("radio", { name: "실행 파일 경로" })).toBeChecked();
    expect(within(dialog).getByLabelText("경로")).toHaveValue(path);
    expect(within(dialog).getByLabelText("실행 환경")).toHaveValue(environment);
    expect(within(dialog).getByLabelText(/작업 폴더/)).toHaveValue(cwd ?? "");
    await user.click(within(dialog).getByRole("button", { name: "취소" }));
    expect(calls.filter((call) => call.path === registration)).toHaveLength(0);

    await user.click(within(card).getByRole("button", { name: "나중에" }));
    expect(screen.queryByRole("article", { name: "Flash" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /도구 4개/ }));
    const actions = screen.getAllByRole("button", { name: "실행 파일 등록 확인" });
    expect(actions).toHaveLength(2);
    await user.click(actions[0]!);
    const reopened = screen.getByRole("dialog", { name: "실행 파일 등록 확인" });
    await user.click(within(reopened).getByRole("button", { name: "등록" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(calls.filter((call) => call.path === registration).map((call) => call.body)).toEqual([
      { ...payload, kind: "program", args: [], description: null },
    ]);
  });

  it.each(["default", "acceptEdits", "plan"])("starts Claude with full access despite saved %s and offers only plan", async (saved) => {
    localStorage.setItem(runOptionsStorageKey("claude"), JSON.stringify({ permission_mode: saved }));
    const user = userEvent.setup();
    const base = "/agent/w1/claude/api";
    const stream = eventStream();
    const next = eventStream();
    const activities: AgentActivity[] = [];
    const messages = `${base}/sessions/s1/messages`;
    const catalog = {
      ...reasoningCatalog(), provider: "claude", label: "Claude",
      models: [{ ...reasoningCatalog().models[0], id: "claude-haiku-5-5", label: "Haiku" }],
      permission_modes: [{ id: "bypassPermissions", label: "로컬 전체 권한", available: true }, { id: "plan", label: "플랜", available: true }],
      defaults: { model: "claude-haiku-5-5", permission_mode: "bypassPermissions" },
    };
    const { calls } = renderStudio(
      <AgentChat workspace={workspaceFixture()} provider={provider} active sessionId="s1"
        onSessionChange={() => {}} activeTerminal={null} onActivity={(activity) => activities.push(activity)} />,
      { routes: {
        "GET /api/studio/agent/models/claude": { catalog },
        [`GET ${base}/sessions/s1`]: { id: "s1", messages: [] },
        [`POST ${messages}`]: vi.fn().mockImplementationOnce(() => stream.response()).mockImplementationOnce(() => next.response()),
      } },
    );
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "확인{Enter}");
    await waitFor(() => expect(calls.some((call) => call.path.endsWith("/messages"))).toBe(true));
    act(() => stream.send({ type: "run_started", run_id: "r1", session_id: "s1" }));
    await user.click(await screen.findByRole("button", { name: /Haiku/ }));
    const picker = within(await screen.findByRole("dialog", { name: "모델 설정" }));
    await user.click(picker.getByText("권한", { selector: "summary span" }));
    const permissions = within(picker.getByRole("radiogroup", { name: "권한" }));
    const bodies = () => calls.filter((call) => call.path === messages).map((call) => call.body);
    expect(bodies()[0]).toMatchObject({ options: { permission_mode: "bypassPermissions" } });
    expect(permissions.getAllByRole("radio")).toHaveLength(2);
    expect(permissions.getByRole("radio", { name: "로컬 전체 권한" })).toBeChecked();
    const plan = permissions.getByRole("radio", { name: "플랜" });
    await user.click(plan);
    expect(plan).toBeChecked();
    expect(calls.some((call) => call.path.endsWith("/permission-mode"))).toBe(false);
    await user.keyboard("{Escape}");
    act(() => stream.send({ type: "run_completed", run_id: "r1" }));
    await waitFor(() => expect(activities.at(-1)).toBe("completed"));
    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "조사{Enter}");
    await waitFor(() => expect(bodies()[1]).toMatchObject({ options: { permission_mode: "plan" } }));
    act(() => next.send({ type: "run_completed", run_id: "r2" }));
  });

  it("keeps answers through paging, minimizing and switching to a parallel approval", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/local/api";
    const stream = eventStream();
    const path = `${base}/sessions/live/runs/r1`;
    const { calls } = renderStudio(
      <AgentChat workspace={workspaceFixture()} provider={localProvider} active sessionId="live"
        onSessionChange={() => {}} activeTerminal={null} />,
      { routes: {
        "GET /api/studio/agent/models/local": { catalog: null },
        [`GET ${base}/sessions/live`]: { id: "live", messages: [] },
        [`POST ${base}/sessions/live/messages`]: () => stream.response(),
        [`POST ${path}/approvals/a1`]: () => new Response(null, { status: 204 }),
        [`POST ${path}/inputs/q1`]: () => new Response(null, { status: 204 }),
      } },
    );
    const composer = screen.getByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(composer).toBeEnabled());
    await user.type(composer, "테스트 준비{Enter}");
    const questions = [
      { question: "어떤 빌드인가요?", header: "빌드", multiSelect: false,
        options: [{ label: "Debug" }, { label: "Release" }] },
      { question: "어떤 테스트인가요?", header: "범위", multiSelect: true,
        options: [{ label: "단위" }, { label: "통합" }] },
    ];
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "live" });
      stream.send({
        type: "user_input_requested", run_id: "r1", request_id: "q1", call_id: "c1",
        tool_name: "AskUserQuestion", request: { kind: "ask_user_question", questions }, expires_at: null,
      });
    });
    const popup = await screen.findByRole("dialog", { name: "질문이 있어요" });
    expect(popup.closest(".alc-messages")).toBeNull();
    const panel = within(popup);
    expect(panel.getByText("1 / 2")).toBeVisible();
    expect(panel.queryByText("어떤 테스트인가요?")).toBeNull();
    expect(panel.getByRole("button", { name: "다음" })).toBeDisabled();
    await user.click(panel.getByRole("radio", { name: "Debug" }));
    await user.click(panel.getByRole("button", { name: "메모 추가" }));
    await user.type(panel.getByRole("textbox", { name: "메모" }), "로그 포함");
    await user.click(panel.getByRole("button", { name: "다음" }));
    expect(panel.getByText("2 / 2")).toBeVisible();
    expect(panel.getByRole("button", { name: "답변 보내기" })).toBeDisabled();
    await user.click(panel.getByRole("checkbox", { name: "단위" }));
    await user.type(panel.getByRole("textbox", { name: "기타 답변 입력" }), "수동");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(calls.filter((call) => call.path.startsWith(path))).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: /질문이 있어요 다시 열기/ }));
    act(() => stream.send({
      type: "tool_approval_requested", run_id: "r1", request_id: "a1",
      tool_name: "terminal_run", details: "make all",
    }));
    await user.click(await panel.findByRole("button", { name: /다음 요청/ }));
    expect(screen.getByRole("dialog", { name: "도구 실행 승인 요청" })).toHaveTextContent("make all");
    await user.click(panel.getByRole("button", { name: "거절" }));
    expect(calls.find((call) => call.path.endsWith("/approvals/a1"))?.body).toEqual({ decision: "deny" });
    act(() => stream.send({ type: "tool_approval_resolved", run_id: "r1", request_id: "a1", resolution: "deny" }));
    expect(await panel.findByRole("checkbox", { name: "단위" })).toBeChecked();
    expect(panel.getByRole("textbox", { name: "기타 답변 입력" })).toHaveValue("수동");
    await user.click(panel.getByRole("button", { name: "이전" }));
    expect(panel.getByRole("radio", { name: "Debug" })).toBeChecked();
    expect(panel.getByRole("textbox", { name: "메모" })).toHaveValue("로그 포함");
    await user.click(panel.getByRole("button", { name: "다음" }));
    await user.click(panel.getByRole("button", { name: "답변 보내기" }));
    expect(calls.filter((call) => call.path.endsWith("/inputs/q1")).map((call) => call.body)).toEqual([{
      action: "answer", answers: { "어떤 빌드인가요?": "Debug", "어떤 테스트인가요?": "단위, 수동" },
      annotations: { "어떤 빌드인가요?": { notes: "로그 포함" } },
    }]);
    act(() => stream.send({ type: "user_input_resolved", run_id: "r1", request_id: "q1", resolution: "answered" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    act(() => stream.send({ type: "run_completed", run_id: "r1" }));
  });

  it("answers question cards, hides the todo list, and keeps the mode a run switched to", async () => {
    const user = userEvent.setup();
    const local: AgentProvider = { id: "local", label: "Local LLM", kind: "local", available: true };
    const base = "/agent/w1/local/api";
    const streams = [eventStream(), eventStream()];
    let sent = 0;
    const activities: AgentActivity[] = [];
    const catalog = {
      provider: "local",
      label: "Local LLM",
      auth_methods: [],
      permission_modes: [
        { id: "default", label: "일반" },
        { id: "bypassPermissions", label: "모두 허용" },
        { id: "plan", label: "계획" },
      ],
      models: [{ id: "m1", label: "m1" }],
      efforts: [],
      defaults: { model: "m1", permission_mode: "default" },
    };
    const { calls } = renderStudio(
      <AgentChat
        workspace={workspaceFixture()}
        provider={local}
        active
        sessionId={undefined}
        onSessionChange={() => {}}
        activeTerminal={null}
        onActivity={(activity) => activities.push(activity)}
      />,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
          "GET /api/studio/agent/models/local": { catalog },
          [`GET ${base}/sessions`]: { sessions: [] },
          [`POST ${base}/sessions`]: { id: "s1", created_at: "2026-12-18T00:00:00Z" },
          [`POST ${base}/sessions/s1/messages`]: () => streams[sent++]!.response(),
          [`POST ${base}/sessions/s1/runs/r1/inputs/q1`]: () => new Response(null, { status: 204 }),
        },
      },
    );

    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "계획 세워 줘{Enter}");
    await waitFor(() => expect(calls.some((call) => call.path === `${base}/sessions/s1/messages`)).toBe(true));
    const first = calls.find((call) => call.path === `${base}/sessions/s1/messages`);
    expect(first?.body).toMatchObject({ tool_approvals: true, user_input: true });

    const question = {
      question: "어느 터미널에서 빌드할까요?",
      header: "터미널",
      options: [
        { label: "build", description: "기존 터미널" },
        { label: "새 터미널", description: "새로 연다" },
      ],
      multiSelect: false,
    };
    const todos = [
      { content: "빌드", status: "in_progress", activeForm: "빌드하는 중" },
      { content: "테스트", status: "pending", activeForm: "테스트하는 중" },
    ];
    act(() => {
      streams[0]!.send({ type: "run_started", run_id: "r1", session_id: "s1" });
      streams[0]!.send({
        type: "tool_call_started",
        run_id: "r1",
        call_id: "t1",
        tool_name: "TodoWrite",
        arguments: JSON.stringify({ todos }),
      });
      streams[0]!.send({
        type: "tool_call_started",
        run_id: "r1",
        call_id: "c1",
        tool_name: "AskUserQuestion",
        arguments: JSON.stringify({ questions: [question] }),
      });
      streams[0]!.send({
        type: "user_input_requested",
        run_id: "r1",
        request_id: "q1",
        call_id: "c1",
        tool_name: "AskUserQuestion",
        request: { kind: "ask_user_question", questions: [question] },
        expires_at: null,
      });
    });

    const card = await screen.findByRole("region", { name: /질문이 있어요/ });
    expect(screen.queryByRole("region", { name: "할 일" })).not.toBeInTheDocument();
    await waitFor(() => expect(activities.at(-1)).toBe("awaiting_user"));

    await user.click(within(card).getByRole("radio", { name: /build/ }));
    await user.click(within(card).getByRole("button", { name: "답변 보내기" }));
    const answer = await waitFor(() => {
      const found = calls.find((call) => call.path === `${base}/sessions/s1/runs/r1/inputs/q1`);
      expect(found).toBeDefined();
      return found;
    });
    expect(answer?.body).toEqual({ action: "answer", answers: { [question.question]: "build" } });

    act(() => {
      streams[0]!.send({ type: "user_input_resolved", run_id: "r1", request_id: "q1", resolution: "answered" });
    });
    await waitFor(() => expect(activities.at(-1)).toBe("running"));

    // A plan approval switches the run's mode (the plan card itself is chat-ui's).
    act(() => {
      streams[0]!.send({ type: "permission_mode_changed", run_id: "r1", mode: "bypassPermissions" });
      streams[0]!.send({ type: "run_completed", run_id: "r1" });
    });
    await waitFor(() => expect(activities.at(-1)).toBe("completed"));

    // The next turn starts in that mode.
    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "계속{Enter}");
    await waitFor(() => expect(sent).toBe(2));
    const second = calls.filter((call) => call.path === `${base}/sessions/s1/messages`)[1];
    expect(second?.body).toMatchObject({ options: { permission_mode: "bypassPermissions" } });
  });

  it("picks up a reasoning choice saved while the panel was hidden and drops a malformed one", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/local/api";
    const key = runOptionsStorageKey("local");
    const stream = eventStream();
    const panel = { setActive: (_active: boolean) => {} };
    function Panel() {
      const [active, setActive] = useState(true);
      panel.setActive = setActive;
      return (
        <AgentChat
          workspace={workspaceFixture()}
          provider={localProvider}
          active={active}
          sessionId={undefined}
          onSessionChange={() => {}}
          activeTerminal={null}
        />
      );
    }
    const { calls } = renderStudio(<Panel />, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
        "GET /api/studio/agent/models/local": { catalog: reasoningCatalog() },
        [`GET ${base}/sessions`]: { sessions: [] },
        [`POST ${base}/sessions`]: { id: "s1", created_at: "2026-12-19T00:00:00Z" },
        [`POST ${base}/sessions/s1/messages`]: () => stream.response(),
      },
    });
    // The model picker chip is named by its summary; "추론" shows when reasoning is on.
    const reasoningOn = "qwen3:8b · 추론";
    const reasoningOff = "qwen3:8b";
    /** Another panel of the same provider saves `saved` while this one is hidden. */
    const savedWhileHidden = (saved: unknown) => {
      act(() => panel.setActive(false));
      window.localStorage.setItem(key, JSON.stringify(saved));
      act(() => panel.setActive(true));
    };

    // The model's own state first: reasoning off.
    expect(await screen.findByRole("button", { name: reasoningOff })).toBeInTheDocument();

    savedWhileHidden({ thinking: true });
    expect(await screen.findByRole("button", { name: reasoningOn })).toBeInTheDocument();

    // The next message carries it.
    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "안녕{Enter}");
    const message = await waitFor(() => {
      const found = calls.find((call) => call.path === `${base}/sessions/s1/messages`);
      expect(found).toBeDefined();
      return found;
    });
    expect(message?.body).toMatchObject({ options: { thinking: true } });

    // Not a boolean: not chosen, so the model's own state (off) shows again rather than "on".
    savedWhileHidden({ thinking: "off" });
    expect(await screen.findByRole("button", { name: reasoningOff })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: reasoningOn })).not.toBeInTheDocument();
    // Nor is it kept as is.
    expect(JSON.parse(window.localStorage.getItem(key) ?? "null")).toEqual({});
  });

  it("ignores saved Codex plan mode for messages and /compact while keeping model and effort", async () => {
    localStorage.setItem(runOptionsStorageKey("codex"), JSON.stringify({ permission_mode: "plan" }));
    const user = userEvent.setup();
    const codex: AgentProvider = { id: "codex", label: "Codex", kind: "codex", available: true };
    const base = "/agent/w1/codex/api";
    const messages = `${base}/sessions/s1/messages`;
    const compact = `${base}/sessions/s1/compact`;
    const stream = eventStream();
    const summary = eventStream();
    const activities: AgentActivity[] = [];
    const choice = (id: string, label: string) => ({ id, label, short_label: null, description: "", available: true, detail: null });
    const catalog: RuntimeCatalog = {
      provider: "codex",
      label: "Codex",
      auth_methods: [],
      permission_modes: [choice("default", "일반"), choice("bypassPermissions", "모두 허용"), choice("plan", "계획")],
      models: [choice("gpt-6.2-sol", "GPT-6.2-Sol"), choice("gpt-6.3-astra", "GPT-6.3-Astra")].map((model) => ({
        ...model, efforts: ["medium", "high"], supports_fast: false, context_window: null,
      })),
      efforts: [choice("medium", "Medium"), {
        ...choice("high", "High"), description: "Greater reasoning depth for complex problems",
      }],
      defaults: { model: "gpt-6.2-sol", effort: "medium", permission_mode: "default", auth: null, fast: false, thinking: null },
    };
    const { calls } = renderStudio(
      <AgentChat workspace={workspaceFixture()} provider={codex} active sessionId="s1"
        onSessionChange={() => {}} activeTerminal={terminalFixture({ id: "serial", vm_id: "vm1", title: "Ubuntu 콘솔" })}
        onActivity={(activity) => activities.push(activity)} />,
      {
        routes: {
          "GET /api/studio/agent/models/codex": { catalog },
          [`GET ${base}/runtime/subscription-usage`]: { weekly_used_percent: 37 },
          [`GET ${base}/sessions/s1`]: { id: "s1", messages: [{ role: "user", id: "m1", content: "이전 요청" }] },
          [`POST ${messages}`]: () => stream.response(),
          [`POST ${compact}`]: () => summary.response(),
        },
      },
    );
    const modelButton = await screen.findByRole("button", { name: /GPT-6.2-Sol/ });
    const weeklyMeter = await screen.findByRole("meter", { name: "주간 사용량" });
    expect(weeklyMeter).toHaveTextContent("주간 사용량37%");
    expect(weeklyMeter.querySelector(".alc-context-fill")).toHaveStyle({ width: "37%" });
    expect(screen.queryByRole("radiogroup", { name: "권한" })).not.toBeInTheDocument();
    await user.click(modelButton);
    const picker = within(await screen.findByRole("dialog", { name: "모델 설정" }));
    await user.click(picker.getByText("GPT-6.3-Astra", { exact: true }));
    await user.click(picker.getByRole("radio", { name: "High" }));
    expect(picker.queryByText("Greater reasoning depth for complex problems")).not.toBeInTheDocument();
    expect(picker.queryByText("권한")).not.toBeInTheDocument();
    expect(picker.queryByRole("radiogroup", { name: "계정" })).not.toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("radiogroup", { name: "권한" })).not.toBeInTheDocument();

    const log = within(screen.getByRole("log", { name: "대화 내용" }));
    expect(log.getByText("이전 요청")).toBeVisible();
    const input = screen.getByRole("textbox", { name: "메시지 입력" });
    await user.type(input, "/");
    expect(screen.getByRole("option", { name: /\/clear/ })).not.toHaveAttribute("aria-disabled");
    await user.type(input, "compact");
    expect(screen.getByRole("option", { name: /\/compact/ })).not.toHaveAttribute("aria-disabled");
    await user.keyboard("{Enter}");
    const options = { model: "gpt-6.3-astra", effort: "high" };
    await waitFor(() => expect(calls.find((call) => call.path === compact)?.body).toMatchObject({ options }));
    expect(await screen.findByText("대화 요약 중…")).toBeVisible();
    act(() => {
      summary.send({ type: "run_started", run_id: "r0", session_id: "s1" });
      summary.send({
        type: "history_compacted", run_id: "r0",
        compaction: { id: "c1", through_message_id: "m1", created_at: "2026-12-21T00:00:00Z" },
      });
      summary.send({ type: "run_completed", run_id: "r0" });
    });
    expect(await screen.findByText("이전 대화를 요약했어요")).toBeVisible();
    expect(log.getByText("이전 요청")).toBeVisible();

    await user.type(input, "빌드 계획을 세워 줘{Enter}");
    await waitFor(() => expect(calls.find((call) => call.path === messages)?.body).toMatchObject({
      options,
      client_context: { active_workspace_id: "w1", active_terminal_id: null },
      tool_approvals: true,
    }));
    for (const path of [messages, compact]) {
      expect(calls.find((call) => call.path === path)?.body).not.toHaveProperty("options.permission_mode", "plan");
    }
    expect(screen.queryByText("Ubuntu 콘솔")).not.toBeInTheDocument();
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "s1" });
      const usage = { input_tokens: 35_000, output_tokens: 700 };
      stream.send({ type: "usage", run_id: "r1", usage });
      stream.send({ type: "context_usage", run_id: "r1", usage, context_window: 51_000 });
      stream.send({ type: "message_completed", run_id: "r1", message: {
        role: "assistant", id: "m2", content: "## 빌드 계획", tool_calls: [],
      } });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    expect(await screen.findByRole("heading", { name: "빌드 계획" })).toBeVisible();
    const meter = screen.getByRole("meter", { name: "컨텍스트 사용량" });
    expect(weeklyMeter.parentElement).toBe(meter.parentElement);
    expect(meter.parentElement?.nextElementSibling).toBe(input.closest(".alc-composer"));
    expect(meter).toHaveTextContent("컨텍스트70%");
    expect(meter.querySelector(".alc-context-fill")).toHaveStyle({ width: "70%" });
    await user.hover(meter);
    expect(meter).toHaveAttribute("title", "컨텍스트 35.7k 토큰");
    await waitFor(() => expect(activities.at(-1)).toBe("completed"));
  });

  it("shows local input estimates on hover without changing the reported meter", async () => {
    const user = userEvent.setup();
    const stream = eventStream();
    const path = "/agent/w1/local/api/sessions/s1";
    const { calls } = renderStudio(
      <AgentChat workspace={workspaceFixture()} provider={localProvider} active sessionId="s1"
        activeTerminal={null} onSessionChange={() => {}} />,
      { routes: {
        "GET /api/studio/agent/models/local": { catalog: reasoningCatalog() },
        [`GET ${path}`]: { id: "s1", messages: [] },
        [`GET ${path}/run`]: { run: null },
        [`POST ${path}/messages`]: () => stream.response(),
      } },
    );
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "안녕{Enter}");
    await waitFor(() => expect(calls.some(call => call.path === path + "/messages")).toBe(true));
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "s1" });
      const budget = {
        model: "qwen3:8b", context_window: 4096, input_budget: 3000, reserved_output_tokens: 1096,
        history: null, tool_results_shortened: false, tools_excluded: 0,
      };
      const request = { type: "context_budget", run_id: "r1", request_index: 1 };
      stream.send({ ...request, budget: { ...budget, source: "local_estimate", input_tokens: 2400 } });
      stream.send({ ...request, budget: { ...budget, source: "reported_usage", input_tokens: 1500 } });
      stream.send({
        type: "usage", run_id: "r1", usage: { input_tokens: 1500, output_tokens: 90 },
        input_chars: { system: 1201, tools: 800, user: 2, assistant: 0, tool_result: 0, images: 0 },
      });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    const meter = await waitFor(() => {
      const current = screen.getByRole("meter", { name: "컨텍스트 사용량" });
      expect(current).toHaveAttribute("aria-valuenow", "50");
      expect(current).toHaveAttribute("aria-describedby");
      return current;
    });
    expect(meter).not.toHaveAttribute("title");
    await user.hover(meter);
    const tooltip = screen.getByRole("tooltip");
    expect(tooltip).toHaveTextContent("입력 1,500 / 3,000 토큰");
    expect(tooltip).toHaveTextContent("시스템 프롬프트301 토큰");
    expect(tooltip).toHaveTextContent("도구 정의200 토큰");
    expect(tooltip).toHaveTextContent("추정치");
    await user.unhover(meter);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("mentions / commands and tracks a /compact stream like a message stream", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/local/api";
    const message = eventStream();
    const summary = eventStream();
    const activities: AgentActivity[] = [];
    const { calls } = renderStudio(
      <AgentChat
        workspace={workspaceFixture()}
        provider={localProvider}
        active
        sessionId={undefined}
        onSessionChange={() => {}}
        activeTerminal={null}
        onActivity={(activity) => activities.push(activity)}
      />,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
          "GET /api/studio/agent/models/local": { catalog: reasoningCatalog() },
          [`GET ${base}/sessions`]: { sessions: [] },
          [`POST ${base}/sessions`]: { id: "s1", created_at: "2026-12-20T00:00:00Z" },
          [`POST ${base}/sessions/s1/messages`]: () => message.response(),
          [`POST ${base}/sessions/s1/compact`]: () => summary.response(),
          [`POST ${base}/sessions/s1/cancel`]: { cancelled: true },
        },
      },
    );
    const input = await screen.findByRole("textbox", { name: "메시지 입력" });
    expect(input).toHaveAttribute("placeholder", "작업 요청 · / 명령 · Shift+Enter 줄바꿈");

    await user.type(input, "안녕{Enter}");
    const sent = await waitFor(() => {
      const found = calls.find((call) => call.path === `${base}/sessions/s1/messages`);
      expect(found).toBeDefined();
      return found;
    });
    act(() => {
      message.send({ type: "run_started", run_id: "r1", session_id: "s1" });
      message.send({
        type: "message_completed",
        run_id: "r1",
        message: { role: "assistant", id: "m1", content: "반가워요", tool_calls: [] },
      });
      message.send({ type: "run_completed", run_id: "r1" });
    });
    await waitFor(() => expect(activities.at(-1)).toBe("completed"));

    // The command list offers /compact; Enter runs it with the message's run options.
    await user.type(input, "/comp");
    expect(screen.getByRole("option", { name: /\/compact/ })).toHaveAttribute("aria-selected", "true");
    await user.keyboard("{Enter}");
    const request = await waitFor(() => {
      const found = calls.find((call) => call.path === `${base}/sessions/s1/compact`);
      expect(found).toBeDefined();
      return found;
    });
    expect(request?.body).toEqual({ options: (sent?.body as { options: unknown }).options });
    // The open summary stream counts as running, before the server's `run_started`.
    await waitFor(() => expect(activities.at(-1)).toBe("running"));
    expect(await screen.findByText("대화 요약 중…")).toBeInTheDocument();

    // Stopping ends the stream without a terminal event; the tracked stream still ends the run.
    act(() => summary.send({ type: "run_started", run_id: "r2", session_id: "s1" }));
    await user.click(await screen.findByRole("button", { name: "중지" }));
    await waitFor(() => expect(activities.at(-1)).toBe("cancelled"));
    expect(screen.queryByText("대화 요약 중…")).not.toBeInTheDocument();
  });

  it.each([
    { searchProvider: localProvider, tool: "ToolSearch" },
    { searchProvider: provider, tool: "tool_search" },
  ])("skips workspace reload after $tool completes", async ({ searchProvider, tool }) => {
    const user = userEvent.setup();
    const base = `/agent/w1/${searchProvider.id}/api`;
    const stream = eventStream();
    const activities: AgentActivity[] = [];
    const { calls } = renderStudio(
      <AgentChat
        workspace={workspaceFixture()}
        provider={searchProvider}
        active
        sessionId={undefined}
        onSessionChange={() => {}}
        activeTerminal={null}
        onActivity={(activity) => activities.push(activity)}
      />,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
          [`GET /api/studio/agent/models/${searchProvider.id}`]: { catalog: null },
          [`GET ${base}/sessions`]: { sessions: [] },
          [`POST ${base}/sessions`]: { id: "s1", created_at: "2026-12-19T00:00:00Z" },
          [`POST ${base}/sessions/s1/messages`]: () => stream.response(),
        },
      },
    );
    const workspaceLoads = () => calls.filter((call) => call.path === "/api/studio/projects/p1/workspaces").length;
    await waitFor(() => expect(workspaceLoads()).toBe(1));

    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "터미널 도구를 찾아 줘{Enter}");
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "s1" });
      stream.send({ type: "tool_call_started", run_id: "r1", call_id: "c1", tool_name: tool, arguments: '{"query":"terminal"}' });
      stream.send({ type: "tool_call_completed", run_id: "r1", call_id: "c1", tool_name: tool, content: '{"tools":["terminal_list"]}', is_error: false });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    await waitFor(() => expect(activities.at(-1)).toBe("completed"));
    await pastReloadDelay();
    expect(workspaceLoads()).toBe(1);
  });

  it("keeps the same stream and title when the panel replaces its activity listener", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/local/api";
    const stream = eventStream();
    const first = vi.fn();
    const second = vi.fn();
    function Panel() {
      const [changed, setChanged] = useState(false);
      return <>
        <button onClick={() => setChanged(true)}>Replace listener</button>
        <AgentChat workspace={workspaceFixture()} provider={localProvider} active sessionId={undefined}
          onSessionChange={() => {}} activeTerminal={null} onActivity={changed ? second : first} />
      </>;
    }
    const { calls } = renderStudio(<Panel />, {
      routes: {
        "GET /api/studio/agent/models/local": { catalog: null },
        [`GET ${base}/sessions`]: { sessions: [] },
        [`POST ${base}/sessions`]: { id: "s1", created_at: "2026-12-19T00:00:00Z" },
        [`POST ${base}/sessions/s1/messages`]: () => stream.response(),
      },
    });
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "테스트{Enter}");
    await waitFor(() => expect(first).toHaveBeenCalledWith("running", "테스트"));
    await user.click(screen.getByRole("button", { name: "Replace listener" }));
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "s1" });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    await waitFor(() => expect(second).toHaveBeenCalledWith("completed", "테스트"));
    expect(first).toHaveBeenLastCalledWith("running", "테스트");
    expect(calls.filter(({ path }) => path === "/api/studio/agent/models/local")).toHaveLength(1);
  });

  it("shows reasoning without changing approval waits or workspace reloads", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/local/api";
    const stream = eventStream();
    const activities: AgentActivity[] = [];
    const { calls } = renderStudio(
      <AgentChat
        workspace={workspaceFixture()}
        provider={localProvider}
        active
        sessionId={undefined}
        onSessionChange={() => {}}
        activeTerminal={null}
        onActivity={(activity) => activities.push(activity)}
      />,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
          "GET /api/studio/agent/models/local": { catalog: null },
          [`GET ${base}/sessions`]: { sessions: [] },
          [`POST ${base}/sessions`]: { id: "s1", created_at: "2026-12-19T00:00:00Z" },
          [`POST ${base}/sessions/s1/messages`]: () => stream.response(),
        },
      },
    );
    const workspaceLoads = () => calls.filter((call) => call.path === "/api/studio/projects/p1/workspaces").length;
    await waitFor(() => expect(workspaceLoads()).toBe(1));

    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "빌드해 줘{Enter}");
    await waitFor(() => expect(calls.some((call) => call.path === `${base}/sessions/s1/messages`)).toBe(true));
    const args = JSON.stringify({ environment_id: "powershell", command: "make all" });

    // Reasoning is grouped even while streaming.
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "s1" });
      stream.send({ type: "thinking_started", run_id: "r1" });
      stream.send({ type: "thinking_delta", run_id: "r1", thinking: "make all로 빌드한다." });
    });
    const activityGroup = await screen.findByRole("button", { name: /추론 1개/ });
    expect(activityGroup).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("region", { name: "생각 내용" })).not.toBeInTheDocument();
    await user.click(activityGroup);
    expect(screen.getByRole("region", { name: "생각 내용" })).toHaveTextContent("make all로 빌드한다.");

    // The Loop's order: the block closes, the message completes, then the tool asks for approval.
    act(() => {
      stream.send({ type: "thinking_completed", run_id: "r1", duration_ms: 2400, redacted: false, incomplete: false });
      stream.send({
        type: "message_completed",
        run_id: "r1",
        message: {
          role: "assistant",
          id: "m1",
          content: "",
          tool_calls: [{ id: "c1", name: "exec_command", arguments: args }],
          thinking: { text: "make all로 빌드한다.", redacted: false, incomplete: false, duration_ms: 2400 },
        },
      });
      stream.send({ type: "tool_call_started", run_id: "r1", call_id: "c1", tool_name: "exec_command", arguments: args });
      stream.send({
        type: "tool_approval_requested",
        run_id: "r1",
        request_id: "a1",
        tool_name: "exec_command",
        details: JSON.stringify({ 명령: "make all" }),
        expires_at: "2026-12-19T01:00:00Z",
      });
    });
    // Waiting for the approval after the block closed.
    await waitFor(() => expect(activities.at(-1)).toBe("awaiting_user"));
    expect(screen.getByRole("button", { name: /작업 2개.*추론 1개.*도구 1개/ })).toBe(activityGroup);
    expect(activityGroup).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("2초 동안 생각함")).toBeInTheDocument();
    await user.click(activityGroup);
    expect(screen.getByRole("region", { name: "도구 실행 승인 요청" })).toBeInTheDocument();
    // No reload was pending before these events, so one they scheduled would have run by now.
    await pastReloadDelay();
    expect(workspaceLoads()).toBe(1);

    act(() => {
      stream.send({ type: "tool_approval_resolved", run_id: "r1", request_id: "a1", resolution: "allow" });
      stream.send({
        type: "tool_call_completed",
        run_id: "r1",
        call_id: "c1",
        tool_name: "exec_command",
        content: "exit_code: 0",
        is_error: false,
      });
    });
    await waitFor(() => expect(activities.at(-1)).toBe("running"));
    // The write tool's completion re-reads them.
    await waitFor(() => expect(workspaceLoads()).toBe(2));

    // That reload has run; the next response reasons again before answering.
    act(() => {
      stream.send({ type: "thinking_started", run_id: "r1" });
      stream.send({ type: "thinking_delta", run_id: "r1", thinking: "빌드가 끝났다." });
    });
    const nextActivity = await screen.findByRole("button", { name: /^추론 1개/ });
    const approved = screen.getByText(/이번 호출을 허용했습니다\./).closest("details");
    expect(approved?.previousElementSibling).toBe(activityGroup.closest(".alc-tools"));
    expect(approved?.nextElementSibling).toBe(nextActivity.closest(".alc-tools"));
    expect(activityGroup).toHaveAttribute("aria-expanded", "false");
    act(() => {
      stream.send({ type: "thinking_completed", run_id: "r1", duration_ms: 1500, redacted: false, incomplete: false });
    });
    // Reasoning alone schedules no reload.
    await pastReloadDelay();
    expect(workspaceLoads()).toBe(2);

    act(() => {
      stream.send({ type: "text_delta", run_id: "r1", text: "빌드했어요." });
      stream.send({
        type: "message_completed",
        run_id: "r1",
        message: {
          role: "assistant",
          id: "m2",
          content: "빌드했어요.",
          tool_calls: [],
          thinking: { text: "빌드가 끝났다.", redacted: false, incomplete: false, duration_ms: 1500 },
        },
      });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    // The run ends as usual.
    await waitFor(() => expect(activities.at(-1)).toBe("completed"));
    expect(await screen.findByText("빌드했어요.")).toBeInTheDocument();
    await user.click(activityGroup);
    await user.click(nextActivity);
    expect(screen.getAllByRole("region", { name: "생각 내용" }).map((region) => region.textContent))
      .toEqual(["make all로 빌드한다.", "빌드가 끝났다."]);
  });
});
