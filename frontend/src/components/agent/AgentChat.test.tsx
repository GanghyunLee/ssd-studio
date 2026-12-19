import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { AgentProvider } from "../../api";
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
});
