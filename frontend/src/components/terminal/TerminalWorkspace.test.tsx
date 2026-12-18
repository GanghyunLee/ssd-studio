import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Terminal } from "../../api";
import {
  environmentFixture,
  FakeWebSocket,
  projectFixture,
  renderStudio,
  terminalFixture,
  workspaceFixture,
} from "../../test/harness";
import { TerminalWorkspace } from "./TerminalWorkspace";

// xterm.js needs a real layout engine; the view is covered by the terminal socket tests.
vi.mock("./TerminalView", () => ({
  TerminalView: ({ terminal }: { terminal: Terminal }) => <div data-testid={`xterm-${terminal.id}`} />,
}));

const wsl = environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" });
const ssh = environmentFixture({
  id: "ssh:lab",
  kind: "ssh",
  location: "remote",
  label: "lab",
  detail: "qa@10.0.0.5",
});
const shell = terminalFixture({ id: "t1", title: "PowerShell" });
const agentRun = terminalFixture({
  id: "t2",
  title: "빌드",
  environment: wsl,
  controller: "agent",
  agent_command: "make test",
});
const otherWorkspace = terminalFixture({ id: "t3", title: "다른 곳", workspace_id: "w2" });

function routes(overrides: Record<string, unknown> = {}) {
  return {
    "GET /api/studio/projects": [projectFixture()],
    "GET /api/studio/projects/p1/workspaces": [
      workspaceFixture(),
      workspaceFixture({ id: "w2", path: "D:\\work\\firmware-x", kind: "worktree", branch: "x", is_main: false }),
    ],
    "GET /api/studio/terminals": [shell, agentRun, otherWorkspace],
    "GET /api/studio/environments": [
      environmentFixture(),
      environmentFixture({ id: "cmd", kind: "cmd", label: "CMD", available: false, detail: "cmd.exe를 찾을 수 없음" }),
      wsl,
      ssh,
    ],
    ...overrides,
  };
}

describe("TerminalWorkspace", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
  });

  it("lists the workspace's sessions with location and agent markers", async () => {
    renderStudio(<TerminalWorkspace />, { routes: routes() });

    const tabs = await screen.findAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual([
      expect.stringContaining("PowerShell"),
      expect.stringContaining("빌드"),
    ]);
    expect(tabs[0]).toHaveAttribute("aria-selected", "true");
    expect(tabs[1]).toHaveAccessibleName("빌드, WSL, 에이전트 실행 중");
    // Every session stays mounted (also other workspaces'), only the active one is shown.
    expect(screen.getByTestId("xterm-t3")).toBeInTheDocument();
    // The banner belongs to the shown terminal only.
    expect(screen.queryByText(/make test/)).not.toBeInTheDocument();
  });

  it("keeps sessions of a removed workspace reachable", async () => {
    renderStudio(<TerminalWorkspace />, {
      routes: routes({ "GET /api/studio/projects/p1/workspaces": [workspaceFixture()] }),
    });

    await waitFor(() =>
      expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
        expect.stringContaining("PowerShell"),
        expect.stringContaining("빌드"),
        expect.stringContaining("다른 곳"),
      ]),
    );
  });

  it("shows the agent banner and takes control back", async () => {
    const user = userEvent.setup();
    const takeovers: unknown[] = [];
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "POST /api/studio/terminals/t2/takeover": ({ body }: { body: unknown }) => {
          takeovers.push(body);
          return { ...agentRun, controller: "user", agent_command: null };
        },
      }),
    });

    await user.click(await screen.findByRole("tab", { name: /빌드/ }));
    const banner = screen.getByRole("status", { name: "에이전트 실행 중" });
    expect(within(banner).getByText("make test")).toBeInTheDocument();

    // The banner takes its own row above the terminal (it does not cover the first lines).
    const panel = screen.getByRole("tabpanel", { name: /빌드/ });
    const slot = banner.parentElement!;
    expect(slot).toHaveAttribute("data-open");
    expect(panel.firstElementChild).toBe(slot);
    expect(slot.nextElementSibling).toContainElement(screen.getByTestId("xterm-t2"));

    await user.click(within(banner).getByRole("button", { name: /제어권 가져오기/ }));
    await waitFor(() => expect(takeovers).toEqual([{ interrupt: false }]));
    // The returned terminal is applied right away (no need to wait for terminals_changed); the
    // row briefly says control came back, then closes.
    await waitFor(() => expect(screen.queryByRole("status", { name: "에이전트 실행 중" })).not.toBeInTheDocument());
    expect(screen.getByRole("status", { name: "제어권 돌아옴" })).toBeInTheDocument();
    await waitFor(() => expect(slot).not.toHaveAttribute("data-open"), { timeout: 2000 });
    expect(screen.queryByRole("status", { name: "제어권 돌아옴" })).not.toBeInTheDocument();
  });

  it("reserves the banner row for hidden agent terminals too, so switching tabs does not resize them", async () => {
    renderStudio(<TerminalWorkspace />, { routes: routes() });
    await screen.findAllByRole("tab");
    const hiddenAgentLayer = screen.getByTestId("xterm-t2").closest(".ss-terminal-layer")!;
    expect(hiddenAgentLayer.querySelector(".ss-agent-slot")).toHaveAttribute("data-open");
    expect(hiddenAgentLayer.querySelector(".ss-agent-banner")).toBeNull();
  });

  it("drops failure toasts once the session has expired", async () => {
    const user = userEvent.setup();
    const { session } = renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "POST /api/studio/terminals": () =>
          new Response(JSON.stringify({ error: { code: "unauthenticated", message: "x" } }), { status: 401 }),
      }),
    });
    await screen.findAllByRole("tab");
    await user.click(screen.getByRole("button", { name: "새 터미널" }));
    await user.click(within(screen.getByRole("menu", { name: "새 터미널" })).getByRole("menuitem", { name: /Ubuntu/ }));

    await waitFor(() => expect(session.isExpired()).toBe(true));
    // Let the failed request's catch (which calls notify.error) run.
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("refetches sessions on terminals_changed (e.g. a terminal opened by the agent)", async () => {
    let list: Terminal[] = [shell];
    const { calls } = renderStudio(<TerminalWorkspace />, {
      routes: routes({ "GET /api/studio/terminals": () => list }),
    });
    await screen.findByRole("tab", { name: /PowerShell/ });
    const listCalls = () => calls.filter((call) => call.path === "/api/studio/terminals");
    expect(listCalls()).toHaveLength(1);

    // The list was fetched before the socket listened: the first open refetches it.
    const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"));
    if (!events) throw new Error("events socket missing");
    act(() => events.open());
    await waitFor(() => expect(listCalls()).toHaveLength(2));

    list = [shell, terminalFixture({ id: "t9", title: "agent shell", controller: "agent" })];
    act(() => events.receive({ type: "terminals_changed" }));
    expect(await screen.findByRole("tab", { name: /agent shell/ })).toBeInTheDocument();
    expect(listCalls()).toHaveLength(3);
  });

  it("groups the new-terminal menu by location and explains unavailable environments", async () => {
    const user = userEvent.setup();
    const created: unknown[] = [];
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "POST /api/studio/terminals": ({ body }: { body: unknown }) => {
          created.push(body);
          return terminalFixture({ id: "t5", title: "lab", environment: ssh });
        },
      }),
    });
    await screen.findAllByRole("tab");

    await user.click(screen.getByRole("button", { name: "새 터미널" }));
    const menu = screen.getByRole("menu", { name: "새 터미널" });
    expect(within(menu).getByRole("group", { name: "로컬" })).toBeInTheDocument();
    expect(within(menu).getByRole("group", { name: "WSL" })).toBeInTheDocument();
    const cmd = within(menu).getByRole("menuitem", { name: /CMD/ });
    expect(cmd).toHaveAttribute("aria-disabled", "true");
    expect(cmd).toHaveTextContent("cmd.exe를 찾을 수 없음");

    await user.click(within(menu).getByRole("menuitem", { name: /lab/ }));
    await waitFor(() => expect(created).toEqual([{ environment_id: "ssh:lab", workspace_id: "w1" }]));
    expect(await screen.findByRole("tab", { name: /lab/, selected: true })).toBeInTheDocument();
  });

  it("starts local and WSL shells in the workspace folder (the server converts the path)", async () => {
    const user = userEvent.setup();
    const created: unknown[] = [];
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "POST /api/studio/terminals": ({ body }: { body: unknown }) => {
          created.push(body);
          return terminalFixture({ id: "t6", title: "Ubuntu", environment: wsl });
        },
      }),
    });
    await screen.findAllByRole("tab");

    await user.click(screen.getByRole("button", { name: "새 터미널" }));
    await user.click(within(screen.getByRole("menu", { name: "새 터미널" })).getByRole("menuitem", { name: /Ubuntu/ }));
    await waitFor(() =>
      expect(created).toEqual([{ environment_id: "wsl:Ubuntu", workspace_id: "w1", cwd: workspaceFixture().path }]),
    );
  });

  it("asks before closing a running session", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<TerminalWorkspace />, {
      routes: routes({ "DELETE /api/studio/terminals/t1": () => new Response(null, { status: 204 }) }),
    });
    await user.click(await screen.findByRole("button", { name: "PowerShell 닫기" }));
    const dialog = screen.getByRole("dialog", { name: "터미널 닫기" });
    await user.click(within(dialog).getByRole("button", { name: "종료하고 닫기" }));
    await waitFor(() => expect(screen.queryByRole("tab", { name: /PowerShell/ })).not.toBeInTheDocument());
    expect(calls.some((call) => call.method === "DELETE" && call.path === "/api/studio/terminals/t1")).toBe(true);
  });

  it("offers quick-start buttons when the workspace has no session", async () => {
    renderStudio(<TerminalWorkspace />, { routes: routes({ "GET /api/studio/terminals": [] }) });
    expect(await screen.findByText("열린 터미널이 없습니다")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /Ubuntu/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /CMD/ })).not.toBeInTheDocument();
  });
});
