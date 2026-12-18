import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import type { AgentProviderCatalog, Project, Workspace } from "../../api";
import { isWorkspaceGone, type WorkspaceList } from "../../state/projects";
import type { Resource } from "../../state/useResource";
import { FakeWebSocket, jsonResponse, projectFixture, renderStudio, workspaceFixture } from "../../test/harness";
import { ProjectSidebar } from "../projects/ProjectSidebar";
import { AgentSidebar, prunePanels } from "./AgentSidebar";

const main = workspaceFixture();
const feature = workspaceFixture({
  id: "w2",
  path: "D:\\work\\firmware-x",
  kind: "worktree",
  branch: "feature/x",
  is_main: false,
});
const providers: AgentProviderCatalog = {
  providers: [{ id: "claude", label: "Claude", kind: "claude", available: true }],
  config_path: "C:\\providers.yaml",
};

/** An SSE response the test writes events into; `cancelled` tells whether the client let go. */
function eventStream() {
  const encoder = new TextEncoder();
  let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  const state = { cancelled: false };
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
    cancel() {
      state.cancelled = true;
    },
  });
  return {
    state,
    response: () => new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    send(event: Record<string, unknown>) {
      controller?.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
    },
    close() {
      controller?.close();
    },
  };
}

function agentRoutes(workspaceId: string, extra: Record<string, unknown> = {}) {
  const base = `/agent/${workspaceId}/claude/api`;
  return {
    [`GET ${base}/runtime`]: { catalog: null },
    [`GET ${base}/sessions`]: { sessions: [] },
    [`POST ${base}/sessions`]: { id: `s-${workspaceId}`, created_at: "2026-12-18T00:00:00Z" },
    ...extra,
  };
}

describe("AgentSidebar", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
  });

  it("keeps a run and its approval request going while another workspace is shown, and points to it", async () => {
    const user = userEvent.setup();
    const stream = eventStream();
    const cancels: string[] = [];
    let workspaceList: Workspace[] = [main, feature];
    let listFails = false;
    const { calls } = renderStudio(
      <>
        <ProjectSidebar hidden={false} />
        <AgentSidebar hidden={false} />
      </>,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": () =>
            listFails ? jsonResponse({ error: { code: "git_error", message: "git busy" } }, 500) : workspaceList,
          "GET /api/studio/agent/providers": providers,
          ...agentRoutes("w1", {
            "POST /agent/w1/claude/api/sessions/s-w1/messages": () => stream.response(),
            "POST /agent/w1/claude/api/sessions/s-w1/cancel": () => {
              cancels.push("w1");
              return { cancelled: true };
            },
          }),
          ...agentRoutes("w2"),
        },
      },
    );

    // Start a run in the main workspace.
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "빌드해 줘{Enter}");
    await waitFor(() => expect(calls.some((call) => call.path.endsWith("/s-w1/messages"))).toBe(true));
    act(() => stream.send({ type: "run_started", run_id: "r1", session_id: "s-w1" }));
    expect(await screen.findByRole("button", { name: "중지" })).toBeInTheDocument();

    // Look at the worktree: its own chat shows, the main workspace's run keeps going.
    await user.click(screen.getByRole("button", { name: "feature/x worktree" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "feature/x worktree" })).toHaveAttribute("aria-current", "true"),
    );
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(cancels).toEqual([]);
    expect(stream.state.cancelled).toBe(false);
    expect(screen.queryByRole("button", { name: "중지" })).not.toBeInTheDocument();
    const mainRow = screen.getByRole("button", { name: /^main/ });
    expect(within(mainRow).getByText("에이전트 작업 중")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "다른 에이전트 작업 1개" })).toBeInTheDocument();

    // A tool approval requested meanwhile is pointed out in the tree and the agent header.
    act(() =>
      stream.send({
        type: "tool_approval_requested",
        run_id: "r1",
        request_id: "a1",
        tool_name: "terminal_run",
        details: "make all",
        expires_at: "2026-12-18T01:00:00Z",
      }),
    );
    await waitFor(() => expect(within(mainRow).getByText("에이전트가 도구 실행 승인을 기다립니다")).toBeInTheDocument());

    // A failed refresh of the workspace list is not a removal: nothing is cancelled or deselected.
    listFails = true;
    act(() => {
      FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"))?.open();
    });
    await waitFor(() => expect(screen.getByText("Workspace를 불러오지 못했습니다")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: "feature/x worktree" })).toHaveAttribute("aria-current", "true");

    expect(cancels).toEqual([]);
    expect(stream.state.cancelled).toBe(false);

    // The header badge leads back; the run and its approval card are still there.
    await user.click(screen.getByRole("button", { name: "다른 에이전트 작업 1개 · 승인 대기 1개" }));
    await user.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: /main/ }));
    expect(await screen.findByRole("button", { name: "이번만 허용" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "중지" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /다른 에이전트 작업/ })).not.toBeInTheDocument();

    // The run ends: the markers go.
    act(() => {
      stream.send({ type: "tool_approval_resolved", run_id: "r1", request_id: "a1", resolution: "allow" });
      stream.send({ type: "run_completed", run_id: "r1", usage: { input_tokens: 1, output_tokens: 1 } });
    });
    await waitFor(() => expect(within(mainRow).queryByText(/에이전트/)).not.toBeInTheDocument());
    expect(cancels).toEqual([]);

    // Removing the worktree (a successful listing without it) lets its panel go.
    listFails = false;
    workspaceList = [main];
    act(() => {
      const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"));
      events?.receive({ type: "projects_changed" });
    });
    await waitFor(() => expect(screen.queryByRole("button", { name: "feature/x worktree" })).not.toBeInTheDocument());
    await waitFor(() => expect(document.querySelectorAll(".ss-agent__panel")).toHaveLength(1));
  });
});

describe("prunePanels", () => {
  const panel = (key: string) => ({ key });
  const order = ["a", "b", "c", "d", "e", "f"];

  it("lets the least recently shown idle panels go beyond the limit, never the shown or busy ones", () => {
    const panels = order.map(panel);
    const result = prunePanels(panels, {
      activeKey: "a",
      isGone: () => false,
      isBusy: (key) => key === "b",
      lastShown: (key) => ({ a: 1, b: 2, c: 3, d: 4, e: 5, f: 6 })[key] ?? 0,
      max: 3,
    });
    expect(result.map((item) => item.key)).toEqual(["a", "b", "f"]);
  });

  it("keeps everything busy even past the limit, and returns the same array when nothing changes", () => {
    const panels = order.slice(0, 4).map(panel);
    const options = { activeKey: "a", isGone: () => false, isBusy: () => true, lastShown: () => 0, max: 2 };
    expect(prunePanels(panels, options)).toBe(panels);
  });

  it("drops panels whose workspace is gone, but not the shown one", () => {
    const panels = order.slice(0, 3).map(panel);
    const result = prunePanels(panels, {
      activeKey: "a",
      isGone: () => true,
      isBusy: () => true,
      lastShown: () => 0,
    });
    expect(result.map((item) => item.key)).toEqual(["a"]);
  });
});

describe("isWorkspaceGone", () => {
  const projects = (data: Project[] | undefined): Resource<Project[]> => ({
    status: data ? "ready" : "loading",
    data,
    error: null,
    reload: () => undefined,
  });
  const list = (status: WorkspaceList["status"], data: Workspace[] | undefined): Record<string, WorkspaceList> => ({
    p1: { status, data, error: null },
  });

  it("is confirmed only by a successful listing", () => {
    const loaded = projects([projectFixture()]);
    expect(isWorkspaceGone(projects(undefined), {}, "p1", "w1")).toBe(false);
    expect(isWorkspaceGone(loaded, list("loading", undefined), "p1", "w1")).toBe(false);
    expect(isWorkspaceGone(loaded, list("error", undefined), "p1", "w1")).toBe(false);
    expect(isWorkspaceGone(loaded, list("error", [feature]), "p1", "w1")).toBe(false);
    expect(isWorkspaceGone(loaded, list("ready", [main]), "p1", "w1")).toBe(false);
    expect(isWorkspaceGone(loaded, list("ready", [feature]), "p1", "w1")).toBe(true);
    // Unregistered project.
    expect(isWorkspaceGone(projects([]), {}, "p1", "w1")).toBe(true);
  });
});
