import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Message } from "@agent-loom/chat-ui";
import { describe, expect, it } from "vitest";
import { projectFixture, renderStudio, workspaceFixture } from "../../test/harness";
import { AppShell } from "./AppShell";

const mainAgent = "/agent/w1/claude/api";
const featureAgent = "/agent/w2/claude/api";
const routes = {
  "GET /api/studio/projects": [projectFixture()],
  "GET /api/studio/projects/p1/workspaces": [workspaceFixture(), workspaceFixture({
    id: "w2", path: "D:\\work\\firmware-x", kind: "worktree", branch: "feature/x", is_main: false,
  })],
  "GET /api/studio/agent/providers": {
    providers: [{ id: "claude", label: "Claude", kind: "claude", available: true }],
    config_path: "C:\\providers.yaml",
  },
  [`GET ${mainAgent}/runtime`]: { catalog: null },
  [`GET ${featureAgent}/runtime`]: { catalog: null },
};

function selectMain() {
  window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
}

function savedPlans(...titles: string[]): Message[] {
  return titles.flatMap((title, index): Message[] => [
    { role: "user", id: `u${index}`, content: "계획을 세워 줘" },
    {
      role: "assistant", id: `a${index}`, content: "",
      tool_calls: [{ id: `c${index}`, name: "ExitPlanMode", arguments: "{}" }],
    },
    {
      role: "tool", id: `t${index}`, tool_call_id: `c${index}`, tool_name: "ExitPlanMode", content: "ok",
      is_error: false, interaction: {
        kind: "exit_plan_mode", plan: `## ${title}`, status: "approved", mode: "default", feedback: null,
      },
    },
  ]);
}

describe("AppShell", () => {
  it("shows the terminal workspace in the centre by default", async () => {
    renderStudio(<AppShell />, { routes: {} });
    expect(await screen.findByRole("region", { name: "터미널" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "실행 파일" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /실행 파일 패널/ })).not.toBeInTheDocument();
    expect(document.getElementById("ssd-studio-centre")).toBeNull();
  });

  it("forgets the old centre split on start", () => {
    window.localStorage.setItem("ssd-studio.layout.centre", '{"terminals":68,"artifacts":32}');
    window.localStorage.setItem("react-resizable-panels:ssd-studio.layout.centre", '{"artifacts,terminals":{"layout":[68,32]}}');
    window.localStorage.setItem("ssd-studio.layout.columns", "kept");
    renderStudio(<AppShell />, { routes: {} });
    expect(window.localStorage.getItem("ssd-studio.layout.centre")).toBeNull();
    expect(window.localStorage.getItem("react-resizable-panels:ssd-studio.layout.centre")).toBeNull();
    expect(window.localStorage.getItem("ssd-studio.layout.columns")).toBe("kept");
  });

  it("opens and replaces the centre plan, then restores focus on close or Escape", async () => {
    const user = userEvent.setup();
    selectMain();
    window.localStorage.setItem("ssd-studio.agent.sessions", JSON.stringify({ "w1/claude": "s1" }));
    const { container } = renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainAgent}/sessions/s1`]: { id: "s1", messages: savedPlans("첫 계획", "다음 계획") },
    } });

    const terminals = await screen.findByText("열린 터미널이 없습니다");
    for (const group of await screen.findAllByRole("button", { name: /도구 1개/ })) await user.click(group);
    for (const row of screen.getAllByRole("button", { name: /^ExitPlanMode/ })) await user.click(row);

    const [first, second] = screen.getAllByRole("button", { name: "크게 보기" });
    first!.focus();
    await user.keyboard("{Enter}");
    const view = screen.getByRole("region", { name: "계획 크게 보기" });
    expect(view.parentElement).toBe(container.querySelector(".ss-centre-pane"));
    expect(container.querySelector(".alc-plan-dialog")).toBeNull();
    expect(within(view).getByRole("heading", { name: "계획 검토" })).toHaveFocus();
    expect(within(view).getByRole("heading", { name: "첫 계획" })).toHaveClass("alc-md-h2");

    await user.click(second!);
    expect(screen.getAllByRole("region", { name: "계획 크게 보기" })).toHaveLength(1);
    expect(within(view).queryByRole("heading", { name: "첫 계획" })).not.toBeInTheDocument();
    expect(within(view).getByRole("heading", { name: "다음 계획" })).toBeInTheDocument();
    expect(within(view).getByRole("heading", { name: "계획 검토" })).toHaveFocus();

    await user.keyboard("{Escape}");
    expect(view).not.toBeInTheDocument();
    expect(second).toHaveFocus();
    expect(screen.getByText("열린 터미널이 없습니다")).toBe(terminals);

    await user.click(first!);
    await user.click(within(screen.getByRole("region", { name: "계획 크게 보기" })).getByRole("button", { name: "닫기" }));
    expect(screen.queryByRole("region", { name: "계획 크게 보기" })).not.toBeInTheDocument();
    expect(first).toHaveFocus();
  });

  it("shows only the current workspace's plan and keeps the others when switching", async () => {
    const user = userEvent.setup();
    selectMain();
    window.localStorage.setItem("ssd-studio.agent.sessions", JSON.stringify({ "w1/claude": "s1", "w2/claude": "s2" }));
    renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainAgent}/sessions/s1`]: { id: "s1", messages: savedPlans("메인 계획") },
      [`GET ${featureAgent}/sessions/s2`]: { id: "s2", messages: savedPlans("워크트리 계획") },
    } });

    const openPlan = async () => {
      await user.click(await screen.findByRole("button", { name: /도구 1개/ }));
      await user.click(screen.getByRole("button", { name: /^ExitPlanMode/ }));
      await user.click(screen.getByRole("button", { name: "크게 보기" }));
    };
    await openPlan();
    const feature = screen.getByRole("button", { name: "feature/x worktree" });
    const main = screen.getByRole("button", { name: /^main/ });
    await user.click(feature);
    expect(screen.queryByRole("region", { name: "계획 크게 보기" })).not.toBeInTheDocument();
    await openPlan();
    expect(screen.getByRole("region", { name: "계획 크게 보기" })).toHaveTextContent("워크트리 계획");

    await user.click(main);
    expect(screen.getByRole("region", { name: "계획 크게 보기" })).toHaveTextContent("메인 계획");
    expect(within(screen.getByRole("region", { name: "계획 크게 보기" }))
      .getByRole("heading", { name: "계획 검토" })).not.toHaveFocus();
    await user.click(feature);
    expect(screen.getByRole("region", { name: "계획 크게 보기" })).toHaveTextContent("워크트리 계획");
  });

  it("updates a pending plan from the stream and returns to the agent if its card is gone", async () => {
    const user = userEvent.setup();
    selectMain();
    const encoder = new TextEncoder();
    let controller: ReadableStreamDefaultController<Uint8Array>;
    const readable = new ReadableStream<Uint8Array>({ start: (value) => { controller = value; } });
    const send = (event: object) => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainAgent}/sessions`]: { sessions: [] },
      [`POST ${mainAgent}/sessions`]: { id: "s1", created_at: "2026-12-18T00:00:00Z" },
      [`POST ${mainAgent}/sessions/s1/messages`]: () =>
        new Response(readable, { headers: { "Content-Type": "text/event-stream" } }),
    } });

    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    composer.focus();
    await user.keyboard("계획 세워 줘{Enter}");
    await waitFor(() => expect(calls.map((call) => call.path)).toContain(`${mainAgent}/sessions/s1/messages`));
    act(() => {
      send({ type: "run_started", run_id: "r1", session_id: "s1" });
      send({
        type: "user_input_requested", run_id: "r1", call_id: "c1", request_id: "p1", tool_name: "ExitPlanMode",
        request: {
          kind: "exit_plan_mode", plan: "## 검증 순서", modes: [{ id: "default", label: "일반" }], default_mode: "default",
        },
        expires_at: null,
      });
    });
    const agent = screen.getByRole("complementary", { name: "에이전트" });
    const opener = await within(agent).findByRole("button", { name: "크게 보기" });
    await user.click(opener);
    const centre = within(screen.getByRole("region", { name: "계획 크게 보기" }));
    expect(centre.getByRole("status")).toHaveTextContent("대기 중");
    expect(centre.getByText("승인·피드백은 오른쪽 에이전트 패널에서")).toBeInTheDocument();
    expect(centre.queryByRole("button", { name: "승인하고 실행" })).not.toBeInTheDocument();

    act(() => send({ type: "user_input_resolved", run_id: "r1", request_id: "p1", resolution: "approved" }));
    await waitFor(() => expect(centre.getByRole("status")).toHaveTextContent("승인됨"));
    expect(centre.queryByText("승인·피드백은 오른쪽 에이전트 패널에서")).not.toBeInTheDocument();
    expect(opener).not.toBeInTheDocument();
    expect(centre.getByRole("heading", { name: "계획 검토" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("complementary", { name: "에이전트" })).toHaveFocus();

    act(() => send({ type: "run_completed", run_id: "r1" }));
    await waitFor(() => expect(screen.getByRole("textbox", { name: "메시지 입력" })).toBeEnabled());
  });
});
