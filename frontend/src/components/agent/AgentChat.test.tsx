import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { AgentProvider } from "../../api";
import type { AgentActivity } from "../../state/agentActivity";
import { environmentFixture, projectFixture, renderStudio, workspaceFixture } from "../../test/harness";
import { AgentChat } from "./AgentChat";

const provider: AgentProvider = { id: "claude", label: "Claude", kind: "claude", available: true };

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
          [`GET ${base}/runtime`]: { catalog: null },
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

  it("answers question cards, shows todos and keeps the mode a run switched to", async () => {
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
          [`GET ${base}/runtime`]: { catalog },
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

    // The todo list sits above the composer; a question counts as waiting for the user.
    expect(await screen.findByRole("region", { name: "할 일" })).toHaveTextContent("할 일 0/2");
    const card = await screen.findByRole("region", { name: /질문이 있어요/ });
    await waitFor(() => expect(activities.at(-1)).toEqual({ running: true, awaitingUser: true }));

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
    await waitFor(() => expect(activities.at(-1)).toEqual({ running: true, awaitingUser: false }));

    // A plan approval switches the run's mode (the plan card itself is chat-ui's).
    act(() => {
      streams[0]!.send({ type: "permission_mode_changed", run_id: "r1", mode: "bypassPermissions" });
      streams[0]!.send({ type: "run_completed", run_id: "r1" });
    });
    await waitFor(() => expect(activities.at(-1)).toEqual({ running: false, awaitingUser: false }));

    // The next turn starts in that mode.
    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "계속{Enter}");
    await waitFor(() => expect(sent).toBe(2));
    const second = calls.filter((call) => call.path === `${base}/sessions/s1/messages`)[1];
    expect(second?.body).toMatchObject({ options: { permission_mode: "bypassPermissions" } });
  });
});
