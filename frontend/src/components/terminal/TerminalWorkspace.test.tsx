import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Terminal } from "../../api";
import { useSelection } from "../../state/selection";
import {
  bootstrapFixture,
  environmentFixture,
  FakeWebSocket,
  jsonResponse,
  projectFixture,
  renderStudio,
  terminalFixture,
  workspaceFixture,
} from "../../test/harness";
import { TerminalView, type TerminalViewProps } from "./TerminalView";
import { TerminalWorkspace } from "./TerminalWorkspace";

// xterm.js needs a real layout engine; the view is covered by the terminal socket tests.
vi.mock("./TerminalView", () => ({
  TerminalView: vi.fn(({ terminal }: TerminalViewProps) => <div data-testid={`xterm-${terminal.id}`} />),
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

function routes(overrides: Record<string, unknown> = {}, sshEnvironment = ssh) {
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
      sshEnvironment,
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

  it("forgets activity and reconnect indicators when a session disappears", async () => {
    let list = [shell, agentRun];
    renderStudio(<TerminalWorkspace />, { routes: routes({ "GET /api/studio/terminals": () => list }) });
    await screen.findByRole("tab", { name: /빌드/ });
    const [view] = vi.mocked(TerminalView).mock.calls.findLast(([props]) => props.terminal.id === "t2")!;
    act(() => {
      view.onOutput("t2");
      view.onConnectionChange("t2", "reconnecting");
    });
    expect(screen.getByRole("tab", { name: /빌드.*재연결 중, 새 출력/ })).toBeInTheDocument();

    const events = FakeWebSocket.instances.find(socket => socket.url.endsWith("/api/studio/events"))!;
    list = [shell];
    await act(async () => events.open());
    expect(screen.queryByRole("tab", { name: /빌드/ })).toBeNull();
    list = [shell, agentRun];
    act(() => events.receive({ type: "terminals_changed" }));
    await screen.findByRole("tab", { name: "빌드, WSL, 에이전트 실행 중" });
  });

  it("keeps IME composition in a tab rename and restores tab focus on Escape", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, { routes: routes() });
    const tab = await screen.findByRole("tab", { name: /PowerShell/ });
    tab.focus();
    await user.keyboard("{F2}");
    const name = screen.getByRole("textbox", { name: "터미널 이름" });
    fireEvent.change(name, { target: { value: "빌드 중" } });
    fireEvent.keyDown(name, { key: "Enter", isComposing: true });
    expect(name).toHaveFocus();
    expect(name).toHaveValue("빌드 중");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.getByRole("tab", { name: /PowerShell/ })).toHaveFocus());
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

  it("groups duplicate names by SSH id, opens on the empty PC and restores both selections", async () => {
    const user = userEvent.setup();
    const second = { ...ssh, id: "ssh:second", detail: "qa@10.0.0.6", shared_login: true };
    const one = terminalFixture({ id: "a", environment: ssh, title: "lab" });
    const two = { ...one, id: "b" };
    const created = { ...one, id: "c", environment: second };
    const { calls } = renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/environments": [wsl, ssh, second],
      "GET /api/studio/terminals": [shell, one, two, { ...otherWorkspace, environment: second }],
      "POST /api/studio/terminals": created,
    }) });
    await screen.findByRole("tab", { name: /PowerShell/ });
    const mode = (name: string) => user.click(screen.getByRole("button", { name }));
    expect(screen.queryByRole("group", { name: "터미널 보기" })).toBeNull();
    const hosts = within(screen.getByRole("navigation", { name: "PC 목록" })).getAllByRole("button", { name: /lab/ });
    await user.click(hosts[0]!);
    expect(hosts).toHaveLength(2);
    expect(hosts[0]).toHaveAccessibleName(/lab.*2개.*10\.0\.0\.5/);
    expect(hosts[1]).toHaveAccessibleName(/lab.*0개.*10\.0\.0\.6/);
    const tabs = screen.getAllByRole("tab");
    expect(tabs).toHaveLength(2);
    await user.click(tabs[1]!);
    await user.click(hosts[1]!);
    expect(screen.queryByRole("tab")).toBeNull();
    expect(screen.queryByRole("tabpanel")).toBeNull();
    expect(screen.queryByRole("region", { name: "터미널 도크" })).toBeNull();
    await mode("터미널 열기");
    expect(await screen.findByRole("tabpanel")).toContainElement(screen.getByTestId("xterm-c"));
    expect(calls.filter((call) => call.method === "POST").map((call) => call.body))
      .toEqual([{ environment_id: second.id, workspace_id: "w1" }]);
    expect(hosts[1]).toHaveAccessibleName(/1개/);
    await user.click(screen.getByRole("button", { name: /이 PC/ }));
    expect(screen.getByRole("tab", { selected: true })).toHaveTextContent("PowerShell");
    await user.click(hosts[1]!);
    expect(screen.getByRole("tabpanel")).toContainElement(screen.getByTestId("xterm-c"));
    await user.click(screen.getByRole("button", { name: /10\.0\.0\.5/ }));
    expect(screen.getByRole("tabpanel")).toContainElement(screen.getByTestId("xterm-b"));
  });

  it("opens only checked PCs with their original connection versions and keeps browsing independent", async () => {
    const user = userEvent.setup();
    const first = { ...ssh, connection_version: "v1" };
    const second = { ...ssh, id: "ssh:b", connection_version: "v2", detail: "qa@10.0.0.6" };
    const third = { ...ssh, id: "ssh:c", detail: "qa@10.0.0.7" };
    const environments = [first, second, third];
    const { calls } = renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/environments": () => environments,
      "POST /api/studio/terminals": ({ body }: { body: { environment_id: string } }) =>
        terminalFixture({ id: body.environment_id, environment: environments.find((e) => e.id === body.environment_id)! }),
    }) });
    await user.click(await screen.findByRole("button", { name: /10\.0\.0\.7/ }));
    await user.click(screen.getByRole("button", { name: "전체 선택" }));
    await user.click(screen.getByRole("checkbox", { name: /10\.0\.0\.7/ }));
    const open = screen.getByRole("button", { name: "선택 PC 터미널 열기" });
    await user.click(open);
    expect(calls.filter((call) => call.method === "POST").map((call) => call.body)).toEqual([
      { environment_id: first.id, connection_version: "v1", workspace_id: "w1" },
      { environment_id: second.id, connection_version: "v2", workspace_id: "w1" },
    ]);
    expect(screen.getByRole("button", { name: /10\.0\.0\.7/ })).toHaveAttribute("aria-pressed", "true");
    environments[0] = { ...first, connection_version: "changed" };
    const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"))!;
    act(() => events.receive({ type: "environments_changed" }));
    await waitFor(() => expect(open).toBeDisabled());
    await user.click(screen.getByRole("button", { name: "전체 해제" }));
    expect(open).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "선택 종료" }));
    expect(open).not.toBeInTheDocument();
  });

  it("does not move back when an SSH connection finishes on another PC", async () => {
    const user = userEvent.setup();
    let finish!: (terminal: Terminal) => void;
    const pending = new Promise<Terminal>((resolve) => { finish = resolve; });
    const second = { ...ssh, id: "ssh:b", label: "Lab B" };
    renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/environments": [ssh, second],
      "POST /api/studio/terminals": () => pending,
    }) });
    await user.click(await screen.findByRole("button", { name: /lab.*0개/ }));
    await user.click(screen.getByRole("button", { name: "터미널 열기" }));
    await user.click(screen.getByRole("button", { name: /Lab B/ }));
    finish(terminalFixture({ id: "late", environment: ssh }));
    await screen.findByRole("button", { name: /lab.*1개/ });
    expect(screen.getByRole("button", { name: /Lab B/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("tab")).toBeNull();
  });

  it("uses SSH settings for an empty catalog and never opens an unavailable host", async () => {
    const user = userEvent.setup();
    const environments = [wsl];
    const { shell: shellActions } = renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/environments": () => environments,
    }) });
    await user.click(await screen.findByRole("button", { name: "SSH 호스트 추가" }));
    expect(shellActions.openSettings).toHaveBeenCalledWith("ssh-add");
    environments.push({ ...ssh, available: false });
    const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"))!;
    act(() => events.open());
    await user.click(await screen.findByRole("button", { name: /lab.*0개/ }));
    expect(await screen.findByRole("button", { name: "터미널 열기" })).toBeDisabled();
  });

  it("remembers PCs per workspace and falls back if the selected host is removed", async () => {
    const user = userEvent.setup();
    const second = { ...ssh, id: "ssh:second", label: "Lab B" };
    let environments = [ssh, second];
    function SwitchScope() {
      const { activeWorkspace, dispatch } = useSelection();
      const workspaceId = activeWorkspace?.id === "w1" ? "w2" : "w1";
      return <button onClick={() => dispatch({ type: "selectWorkspace", projectId: "p1", workspaceId })}>
        {workspaceId}
      </button>;
    }
    renderStudio(<><SwitchScope /><TerminalWorkspace /></>, { routes: routes({
      "GET /api/studio/environments": () => environments,
      "GET /api/studio/terminals": [
        { ...shell, environment: second },
        { ...otherWorkspace, environment: ssh },
      ],
    }) });
    await screen.findByRole("tab", { name: /PowerShell/ });
    await user.click(screen.getByRole("checkbox", { name: /Lab B/ }));
    await user.click(screen.getByRole("button", { name: "w2" }));
    expect(screen.getByRole("checkbox", { name: /Lab B/ })).not.toBeChecked();
    expect(screen.getByRole("tab", { selected: true })).toHaveTextContent("다른 곳");
    await user.click(screen.getByRole("button", { name: /Lab B/ }));
    expect(screen.queryByRole("tabpanel")).toBeNull();
    await user.click(screen.getByRole("button", { name: "w1" }));
    expect(screen.getByRole("checkbox", { name: /Lab B/ })).toBeChecked();
    expect(screen.getByRole("tab", { selected: true })).toHaveTextContent("PowerShell");
    await user.click(screen.getByRole("button", { name: "w2" }));
    expect(screen.queryByRole("tabpanel")).toBeNull();
    environments = [ssh];
    const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"))!;
    act(() => events.receive({ type: "environments_changed" }));
    expect(await screen.findByRole("tab", { selected: true })).toHaveTextContent("다른 곳");
  });

  it("identifies which session on a PC needs an SSH password", async () => {
    const first = terminalFixture({ id: "first", title: "lab", environment: ssh });
    const second = { ...first, id: "second", ssh_password_attempt: 1 };
    renderStudio(<TerminalWorkspace />, { routes: routes({ "GET /api/studio/terminals": [first, second] }) });
    expect(await screen.findByRole("tab", { name: /SSH 비밀번호 입력 필요/ })).toHaveTextContent("인증 확인");
    expect(screen.getByRole("tab", { selected: true })).not.toHaveTextContent("인증 확인");
  });

  it("marks the SSH tab and lets the user respond in the terminal without a takeover", async () => {
    const user = userEvent.setup();
    const pending = terminalFixture({ id: "sudo", title: "lab", environment: ssh, controller: "user", sudo_prompt: true });
    renderStudio(<TerminalWorkspace />, { routes: routes({ "GET /api/studio/terminals": [shell, pending] }) });
    await user.click(await screen.findByRole("button", { name: /lab.*인증 확인/ }));
    await user.click(await screen.findByRole("tab", { name: /lab.*sudo 인증 확인 필요/ }));
    expect(screen.getByRole("alert", { name: "sudo 인증 확인 필요" })).toHaveTextContent("이 터미널에만 직접 입력");
    expect(screen.queryByRole("button", { name: "제어권 가져오기" })).toBeNull();
    expect(document.querySelector('input[type="password"]')).toBeNull();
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

  it.each([false, true])("shows the SSH destination in the new-terminal menu (shared_login=%s)", async (shared_login) => {
    const user = userEvent.setup();
    const created: unknown[] = [];
    const environment = { ...ssh, shared_login };
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "POST /api/studio/terminals": ({ body }: { body: unknown }) => {
          created.push(body);
          return terminalFixture({ id: "t5", title: "lab", environment });
        },
      }, environment),
    });
    await screen.findAllByRole("tab");

    await user.click(screen.getByRole("button", { name: "새 터미널" }));
    const menu = screen.getByRole("menu", { name: "새 터미널" });
    expect(within(menu).getByRole("group", { name: "로컬" })).toBeInTheDocument();
    expect(within(menu).getByRole("group", { name: "WSL" })).toBeInTheDocument();
    const cmd = within(menu).getByRole("menuitem", { name: /CMD/ });
    expect(cmd).toHaveAttribute("aria-disabled", "true");
    expect(cmd).toHaveTextContent("cmd.exe를 찾을 수 없음");

    const sshItem = within(menu).getByRole("menuitem", { name: /lab/ });
    expect(within(sshItem).getByText("qa@10.0.0.5")).toBeInTheDocument();
    await user.click(sshItem);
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

  it("shows a shared SSH start error and can reopen using OpenSSH", async () => {
    const user = userEvent.setup();
    const environment = { ...ssh, shared_login: true };
    const { calls } = renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "GET /api/studio/terminals": [terminalFixture({
          title: "lab", environment, status: "exited", exit_code: 255,
          ssh_start_error: "이 SSH 설정으로 직접 연결할 수 없습니다.",
        })],
        "POST /api/studio/terminals": terminalFixture({ id: "retry", title: "lab", environment: ssh }),
      }),
    });
    expect(await screen.findByText("이 SSH 설정으로 직접 연결할 수 없습니다.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "기본 OpenSSH로 다시 열기" }));
    expect(calls.find((call) => call.method === "POST" && call.path === "/api/studio/terminals")?.body)
      .toMatchObject({ environment_id: ssh.id, openssh: true });
  });

  it("offers quick-start buttons when the workspace has no session", async () => {
    renderStudio(<TerminalWorkspace />, { routes: routes({ "GET /api/studio/terminals": [] }) });
    expect(await screen.findByText("열린 터미널이 없습니다")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /Ubuntu/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /CMD/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "SSH 호스트 추가" })).toBeVisible();
    expect(screen.queryByRole("button", { name: /SSH 호스트 (추가|관리)…/ })).not.toBeInTheDocument();
  });

  it("shares a slow WSL start between quick start and the menu and allows a retry after failure", async () => {
    const user = userEvent.setup();
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => { finish = resolve; });
    const create = vi.fn().mockReturnValueOnce(pending).mockReturnValue(
      terminalFixture({ id: "ready", title: "Ubuntu", environment: wsl }),
    );
    renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [],
      "POST /api/studio/terminals": create,
    }) });
    const quick = await screen.findByRole("button", { name: /Ubuntu/ });
    await user.dblClick(quick);
    expect(quick).toBeDisabled();
    expect(screen.getByText("WSL 터미널 여는 중… Ubuntu")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "새 터미널" }));
    const item = screen.getByRole("menuitem", { name: /Ubuntu/ });
    expect(item).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("menuitem", { name: /PowerShell/ })).not.toHaveAttribute("aria-disabled", "true");
    await user.click(item);
    expect(create).toHaveBeenCalledTimes(1);
    await user.keyboard("{Escape}");
    finish(jsonResponse({ error: { code: "spawn_failed", message: "failed" } }, 503));
    expect(await screen.findByRole("alert")).toHaveTextContent("Ubuntu 터미널을 열지 못했습니다");
    expect(quick).toBeEnabled();
    expect(screen.queryByText(/WSL 터미널 여는 중/)).toBeNull();
    await user.click(quick);
    expect(await screen.findByRole("tab", { name: /Ubuntu/, selected: true })).toBeVisible();
    expect(create).toHaveBeenCalledTimes(2);
  });

  it("reveals quick start when selecting an empty PC with the dock maximized", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, {
      bootstrap: { ...bootstrapFixture, features: { ...bootstrapFixture.features, vm: true } },
      routes: routes({ "GET /api/studio/vms/targets": [] }),
    });
    const host = await screen.findByRole("button", { name: /lab.*0개/ });
    await user.click(screen.getByRole("button", { name: "하단 패널 최대화" }));
    expect(screen.getByTestId("xterm-t1").closest(".ss-terminal-stack")).toHaveAttribute("inert");
    await user.click(host);
    const quick = screen.getByRole("button", { name: "터미널 열기" });
    expect(quick.closest(".ss-terminal-stack")).not.toHaveAttribute("inert");
    expect(screen.getByRole("button", { name: "하단 패널 최대화" })).toBeVisible();
  });

  it("reveals a new session when the dock was maximized during WSL startup", async () => {
    const user = userEvent.setup();
    let finish!: (terminal: Terminal) => void;
    const pending = new Promise<Terminal>((resolve) => { finish = resolve; });
    renderStudio(<TerminalWorkspace />, {
      bootstrap: { ...bootstrapFixture, features: { ...bootstrapFixture.features, vm: true } },
      routes: routes({
        "GET /api/studio/terminals": [],
        "GET /api/studio/vms/targets": [],
        "POST /api/studio/terminals": () => pending,
      }),
    });
    await user.click(await screen.findByRole("button", { name: /Ubuntu/ }));
    await user.click(screen.getByRole("button", { name: "하단 패널 최대화" }));
    finish(terminalFixture({ id: "ready", title: "Ubuntu", environment: wsl }));
    expect(await screen.findByRole("tab", { name: /Ubuntu/, selected: true })).toBeVisible();
    expect(screen.getByTestId("xterm-ready").closest(".ss-terminal-stack")).not.toHaveAttribute("inert");
    expect(screen.getByRole("button", { name: "하단 패널 최대화" })).toBeVisible();
  });

  it("tracks a pending WSL start separately for each workspace", async () => {
    const user = userEvent.setup();
    let finish!: (terminal: Terminal) => void;
    const pending = new Promise<Terminal>((resolve) => { finish = resolve; });
    const create = vi.fn().mockReturnValueOnce(pending).mockReturnValue(
      terminalFixture({ id: "other", workspace_id: "w2", title: "Ubuntu B", environment: wsl }),
    );
    function SwitchWorkspace() {
      const { activeWorkspace, dispatch } = useSelection();
      const workspaceId = activeWorkspace?.id === "w1" ? "w2" : "w1";
      return <button onClick={() => dispatch({ type: "selectWorkspace", projectId: "p1", workspaceId })}>
        {workspaceId}
      </button>;
    }
    renderStudio(<><SwitchWorkspace /><TerminalWorkspace /></>, { routes: routes({
      "GET /api/studio/terminals": [],
      "POST /api/studio/terminals": create,
    }) });
    const quick = () => screen.getByRole("button", { name: /Ubuntu/ });
    await screen.findByRole("button", { name: "w2" });
    await user.click(await screen.findByRole("button", { name: /Ubuntu/ }));
    await user.click(screen.getByRole("button", { name: "w2" }));
    expect(quick()).toBeEnabled();
    await user.click(quick());
    await screen.findByRole("tab", { name: /Ubuntu B/ });
    await user.click(screen.getByRole("button", { name: "w1" }));
    expect(quick()).toBeDisabled();
    finish(terminalFixture({ id: "ready", title: "Ubuntu A", environment: wsl }));
    await screen.findByRole("tab", { name: /Ubuntu A/ });
    expect(create).toHaveBeenCalledTimes(2);
  });

  it("guards reopen from the menu and keeps a newly selected tab when WSL finishes", async () => {
    const user = userEvent.setup();
    let finish!: (terminal: Terminal) => void;
    const pending = new Promise<Terminal>((resolve) => { finish = resolve; });
    const exited = terminalFixture({ id: "old", title: "old", environment: wsl, status: "exited" });
    const create = vi.fn(() => pending);
    renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [exited, shell],
      "POST /api/studio/terminals": create,
    }) });
    await user.click(await screen.findByRole("tab", { name: /old/ }));
    await user.click(screen.getByRole("button", { name: "새 터미널" }));
    await user.click(screen.getByRole("menuitem", { name: /Ubuntu/ }));
    expect(screen.getByRole("button", { name: "같은 환경으로 새 터미널" })).toBeDisabled();
    await user.click(screen.getByRole("tab", { name: /PowerShell/ }));
    finish(terminalFixture({ id: "ready", title: "Ubuntu", environment: wsl }));
    expect(await screen.findByRole("tab", { name: /Ubuntu/ })).toHaveAttribute("aria-selected", "false");
    expect(screen.queryByText(/WSL 터미널 여는 중/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "새 터미널" }));
    expect(screen.getByRole("menuitem", { name: /Ubuntu/ })).not.toHaveAttribute("aria-disabled", "true");
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("opens the SSH registration form from the empty workspace when no host is registered", async () => {
    const user = userEvent.setup();
    const openSettings = vi.fn();
    renderStudio(<TerminalWorkspace />, {
      routes: routes({ "GET /api/studio/terminals": [], "GET /api/studio/environments": [environmentFixture(), wsl] }),
      shell: { openSettings },
    });
    await user.click(await screen.findByRole("button", { name: /SSH 호스트 추가/ }));
    expect(openSettings).toHaveBeenCalledWith("ssh-add");
  });

  it("offers to manage SSH hosts when the registered ones are unavailable", async () => {
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "GET /api/studio/terminals": [],
        "GET /api/studio/environments": [environmentFixture(), { ...ssh, available: false }],
      }),
    });
    expect(await screen.findByRole("button", { name: /SSH 호스트 관리/ })).toBeInTheDocument();
  });
});

describe("TerminalWorkspace artifact terminals", () => {
  const rig = environmentFixture({ id: "wsl:Rig", kind: "wsl", location: "wsl", label: "Rig" });
  const smartArtifact = {
    id: "a1",
    project_id: "p1",
    name: "smart-log",
    kind: "command" as const,
    path: null,
    command: "nvme smart-log /dev/nvme1 | grep temp",
    environment_id: "wsl:Rig",
    args: [],
    cwd: null,
    description: null,
  };
  const passed = terminalFixture({
    id: "a-ok",
    title: "내 이름",
    environment: rig,
    status: "exited",
    exit_code: 0,
    artifact_id: "a1",
    command: "nvme smart-log /dev/nvme1 | grep temp",
  });
  const failed = terminalFixture({ id: "a-fail", title: "fio", status: "exited", exit_code: 3, artifact_id: "a9", command: "fio job.fio" });
  const unknown = terminalFixture({ id: "a-unknown", title: "lost", status: "exited", exit_code: null, artifact_id: "a9", command: "x" });
  const running = terminalFixture({ id: "a-run", title: "long", environment: rig, artifact_id: "a1", command: "sleep 100" });

  function artifactRoutes(overrides: Record<string, unknown> = {}) {
    return routes({
      "GET /api/studio/terminals": [shell, passed, failed, unknown, running],
      "GET /api/studio/environments": [environmentFixture(), rig],
      "GET /api/studio/projects/p1/artifacts": [smartArtifact],
      ...overrides,
    });
  }

  beforeEach(() => {
    FakeWebSocket.reset();
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
  });

  it("shows the exit badge: success, failure or unknown", async () => {
    renderStudio(<TerminalWorkspace />, { routes: artifactRoutes() });
    const badge = async (name: RegExp) =>
      (await screen.findByRole("tab", { name })).querySelector(".ss-tab__exit");
    expect(await badge(/내 이름/)).toHaveAttribute("data-exit", "ok");
    expect(await badge(/내 이름/)).toHaveTextContent("0");
    expect(await badge(/fio/)).toHaveAttribute("data-exit", "failed");
    expect(await badge(/fio/)).toHaveTextContent("3");
    expect(await badge(/lost/)).toHaveAttribute("data-exit", "unknown");
    expect(await badge(/lost/)).toHaveTextContent("–");
    expect(await badge(/long/)).toBeNull();
  });

  it("names the artifact and its command in the tooltip, falling back to the tab title", async () => {
    renderStudio(<TerminalWorkspace />, { routes: artifactRoutes() });
    const renamed = await screen.findByRole("tab", { name: /내 이름/ });
    await waitFor(() => expect(renamed.title).toContain("실행 파일: smart-log"));
    expect(renamed.title).toContain("명령: nvme smart-log /dev/nvme1 | grep temp");
    // Not in the project's list (deleted): the title stands in.
    expect(screen.getByRole("tab", { name: /fio/ }).title).toContain("실행 파일: fio\n명령: fio job.fio");
    expect(screen.getByRole("tab", { name: /PowerShell/ }).title).not.toContain("실행 파일:");
  });

  it("omits the shell dock for artifacts and hides unavailable VM tools", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, { routes: artifactRoutes() });
    const tab = await screen.findByRole("tab", { name: /long/ });
    await user.click(tab);
    expect(screen.queryByRole("region", { name: "허용 디스크 관리" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "터미널 도크" })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "가상 머신" })).not.toBeInTheDocument();
    expect(screen.queryByText("SSD 프로파일")).not.toBeInTheDocument();
  });

  it("keeps Dev on a shell without exposing VM consoles, disk hints or inventory requests", async () => {
    const user = userEvent.setup();
    const guest = terminalFixture({ id: "serial", vm_id: "vm1", title: "게스트", environment: ssh });
    const local = { ...shell, disk_allowlist_enabled: true, test_devices: ["PhysicalDrive1"] };
    const { calls } = renderStudio(<TerminalWorkspace dev />, {
      bootstrap: { ...bootstrapFixture, features: { ...bootstrapFixture.features, vm: true } },
      routes: routes({ "GET /api/studio/terminals": [guest, local] }, { ...ssh, openssh_only: true }),
    });
    const tab = await screen.findByRole("tab", { name: /PowerShell/, selected: true });
    expect(tab.title).not.toMatch(/디스크|PhysicalDrive/);
    expect(screen.getByRole("tabpanel")).toContainElement(screen.getByTestId("xterm-t1"));
    expect(screen.queryByRole("tab", { name: /게스트/ })).toBeNull();
    expect(screen.queryByRole("region", { name: "터미널 도크" })).toBeNull();
    expect(screen.queryByRole("tab", { name: "가상 머신" })).toBeNull();
    const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"))!;
    act(() => {
      events.receive({ type: "test_devices_cleared", terminal_id: local.id });
      events.receive({ type: "disks_changed", machine: local.environment.id, invalidated: true });
    });
    await user.click(screen.getByRole("button", { name: "새 터미널" }));
    expect(screen.getByRole("menuitem", { name: /기본 OpenSSH/ })).toBeVisible();
    expect(screen.queryByText(/가상 머신|디스크/)).toBeNull();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("button", { name: /PC 보기|탭 보기/ })).toBeNull();
    expect(screen.queryByRole("navigation", { name: "PC 목록" })).toBeNull();
    expect(screen.getByRole("tab", { selected: true })).toBe(tab);
    expect(calls.some(({ path }) => path.endsWith("/disks") || path.includes("/vms/"))).toBe(false);
  });

  it("keeps Dev's own tab while preserving SSD's active VM view", async () => {
    const user = userEvent.setup();
    function SwitchStudio() {
      const [dev, setDev] = useState(false);
      return <><button onClick={() => setDev(!dev)}>전환</button><TerminalWorkspace dev={dev} /></>;
    }
    renderStudio(<SwitchStudio />, {
      bootstrap: { ...bootstrapFixture, features: { ...bootstrapFixture.features, vm: true } },
      routes: routes({ "GET /api/studio/vms/targets": [] }),
    });
    await user.click(await screen.findByRole("tab", { name: /빌드/ }));
    await user.click(screen.getByRole("tab", { name: "가상 머신" }));
    const toggle = screen.getByRole("button", { name: "전환" });
    await user.click(toggle);
    expect(screen.getByRole("tab", { selected: true })).toHaveTextContent("PowerShell");
    expect(screen.queryByRole("region", { name: "가상 머신 관리" })).toBeNull();
    await user.click(toggle);
    expect(screen.getByRole("region", { name: "가상 머신 관리" })).toBeVisible();
    expect(screen.getByRole("tab", { name: /빌드/, selected: true })).toBeVisible();
  });

  it("manages VMs without a terminal and shows profiles only as a planned VM feature", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<TerminalWorkspace />, {
      bootstrap: { ...bootstrapFixture, features: { ...bootstrapFixture.features, vm: true } },
      routes: routes({
        "GET /api/studio/terminals": [],
        "GET /api/studio/vms/targets": [{ id: wsl.id, label: wsl.label, platform: "linux", target_version: null }],
      }),
    });
    await screen.findByText("열린 터미널이 없습니다");
    const dock = within(screen.getByRole("tablist", { name: "하단 패널" }));
    expect(dock.getAllByRole("tab").map(tab => tab.textContent)).toEqual(["가상 머신", "SSD 동결건조", "허용 디스크"]);
    const toggle = screen.getByRole("tab", { name: "가상 머신" });
    await user.click(toggle);
    const manager = within(screen.getByRole("region", { name: "가상 머신 관리" }));
    expect(await manager.findByLabelText("VM 실행 대상")).toHaveValue("");
    await user.keyboard("{ArrowRight}");
    expect(dock.getByRole("tab", { name: "SSD 동결건조", selected: true })).toHaveFocus();
    expect(screen.getByText("예정")).toBeVisible();
    expect(calls.some(({ path }) => path.includes("ssd-profiles"))).toBe(false);
    expect(screen.queryByRole("button", { name: /SSD 프로파일/ })).not.toBeInTheDocument();
    await user.click(toggle);
    expect(screen.getByText("열린 터미널이 없습니다")).toBeVisible();
    expect(calls.some(({ path }) => path.endsWith("/disks") || path.endsWith("/vms/status"))).toBe(false);
  });

  it("keeps the SSH warning when switching or collapsing panels and supports profiles without VMs", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<TerminalWorkspace />, {
      bootstrap: { ...bootstrapFixture, features: { ...bootstrapFixture.features, freeze_dry: true } },
      routes: routes({
        "GET /api/studio/terminals": [{ ...shell, environment: ssh }],
        "GET /api/studio/ssd-profiles": { profiles: [] },
      }),
    });
    const warning = await screen.findByText("SSH 자동 조회 꺼짐");
    expect(screen.queryByRole("tab", { name: "가상 머신" })).toBeNull();
    await user.click(screen.getByRole("tab", { name: "SSD 동결건조" }));
    expect(await screen.findByRole("button", { name: "규칙으로 만들기" })).toBeVisible();
    expect(warning).toBeVisible();
    await user.click(screen.getByRole("tab", { name: "허용 디스크" }));
    expect(screen.getByRole("switch", { name: "허용 디스크 사용" })).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: "하단 패널 최대화" }));
    expect(screen.getByTestId("xterm-t1").closest(".ss-terminal-stack")).toHaveAttribute("inert");
    await user.click(screen.getByRole("button", { name: "하단 패널 접기" }));
    expect(screen.getByTestId("xterm-t1").closest(".ss-terminal-stack")).not.toHaveAttribute("inert");
    expect(warning).toBeVisible();
    expect(calls.some(({ path }) => path.endsWith("/disks") || path.includes("/vms/"))).toBe(false);
  });

  it("opens a serial console in the selected workspace and closes only the console tab", async () => {
    const user = userEvent.setup();
    const console = terminalFixture({ id: "serial", title: "Ubuntu 게스트", environment: wsl, vm_id: "vm1" });
    const { calls } = renderStudio(<TerminalWorkspace />, {
      bootstrap: { ...bootstrapFixture, features: { ...bootstrapFixture.features, vm: true } },
      routes: routes({
        "GET /api/studio/vms/targets": [{ id: wsl.id, label: wsl.label, platform: "linux", target_version: null }],
        "GET /api/studio/vms/status": {
          environment_id: wsl.id, state: "running", vm_id: "vm1", machine_id: null, image: "guest.img", iso: null,
          images: ["guest.img"], machines: [], isos: [], qemu: true, qemu_version: "QEMU 10.0", qemu_img: true,
          kvm: false, whpx: false, tcg: true, graphics: false, free_bytes: 64 * 2 ** 30,
          accelerator: "tcg", message: "TCG로 실행합니다. 속도가 느릴 수 있습니다.",
        },
        "POST /api/studio/vms/console": console,
        "DELETE /api/studio/terminals/serial": null,
      }),
    });
    await screen.findByRole("tab", { name: /PowerShell/ });
    expect(calls.filter(({ path }) => path.includes("/vms/"))).toHaveLength(0);

    await user.click(screen.getByRole("tab", { name: "가상 머신" }));
    expect(screen.getByRole("tabpanel", { name: /PowerShell/ })).toContainElement(screen.getByTestId("xterm-t1"));
    expect(screen.getByRole("region", { name: "터미널 도크" })).toHaveTextContent("PowerShell");
    const target = await screen.findByRole("combobox", { name: "VM 실행 대상" });
    expect(calls.filter(({ path }) => path.endsWith("/vms/status"))).toHaveLength(0);
    await user.selectOptions(target, wsl.id);
    expect(await screen.findByText(/속도가 느릴 수 있습니다/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "시리얼 콘솔 열기" }));

    const tab = await screen.findByRole("tab", { name: /Ubuntu 게스트, VM 시리얼 콘솔/ });
    expect(tab).toHaveAttribute("aria-selected", "true");
    expect(calls.find(({ path }) => path.endsWith("/vms/console"))?.body).toEqual({
      environment_id: wsl.id, vm_id: "vm1", workspace_id: "w1",
    });
    expect(screen.getByRole("region", { name: "가상 머신 관리" })).toBeVisible();
    expect(screen.getByText("허용 디스크 사용 불가")).toBeVisible();
    expect(screen.queryByRole("region", { name: "허용 디스크 관리" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Ubuntu 게스트 닫기" }));
    await waitFor(() => expect(tab).not.toBeInTheDocument());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(calls.some(({ path }) => path === "/api/studio/terminals/serial")).toBe(true);
    expect(calls.some(({ path }) => path.endsWith("/vms/stop"))).toBe(false);
    await user.click(screen.getByRole("tab", { name: /PowerShell/ }));
    await user.click(screen.getByRole("tab", { name: "가상 머신" }));
    expect(await screen.findByLabelText("VM 실행 대상")).toHaveValue(wsl.id);
    const firstTab = screen.getByRole("tab", { name: /PowerShell/ });
    expect(firstTab).toHaveAttribute("aria-selected", "true");
    expect(firstTab).toHaveAttribute("tabindex", "0");
    await user.click(screen.getByRole("button", { name: "하단 패널 접기" }));
    expect(firstTab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("region", { name: "터미널 도크" })).toHaveTextContent("PowerShell");
    expect(screen.queryByRole("region", { name: "가상 머신 관리" })).not.toBeInTheDocument();
  });

  it("shares host state across VM tabs, reopens both and closes only the views", async () => {
    const user = userEvent.setup();
    const machines = ["Ubuntu", "Windows"].map((name) => ({
      machine_id: name + "-id", name, guest: "linux", iso: "test.iso", boot: "iso",
      memory_mb: 1024, disk_gb: 2, cpus: 1, force_tcg: false,
    }));
    const instances = machines.map((machine) => ({
      machine_id: machine.machine_id, state: "running", vm_id: machine.name + "-run",
      iso: machine.iso, graphics: true, serial: true, accelerator: "tcg",
    }));
    const status = {
      environment_id: ssh.id, machines, instances, state: "running", vm_id: null,
      isos: ["test.iso"], images: [], qemu: true, qemu_img: true, host_graphics: true,
      host_accelerator: "kvm", free_bytes: 10 * 2 ** 30,
    };
    function ActiveTerminal() {
      return <span data-testid="active-session">{useSelection().activeTerminal?.id}</span>;
    }
    const { calls } = renderStudio(<><TerminalWorkspace /><ActiveTerminal /></>, {
      bootstrap: { ...bootstrapFixture, features: { ...bootstrapFixture.features, vm: true } },
      routes: routes({
        "GET /api/studio/terminals": [shell],
        "GET /api/studio/vms/targets": [
          { id: ssh.id, label: "lab", platform: "linux", target_version: "version" },
          { id: "ssh:unused", label: "unused", platform: "linux", target_version: "other" },
        ],
        "GET /api/studio/vms/status": status,
        "POST /api/studio/vms/power": status,
      }),
    });
    const original = await screen.findByTestId("xterm-t1");
    await waitFor(() => expect(screen.getByTestId("active-session")).toHaveTextContent("t1"));
    const button = (name: string) => screen.getByRole("button", { name });
    const open = async (name: string) => {
      await user.click(button(name + " 열기"));
      expect(screen.getByRole("tab", { name: "VM " + name })).toHaveAttribute("aria-selected", "true");
      expect(screen.getByRole("tabpanel")).toHaveTextContent(name);
      expect(screen.getByTestId("active-session")).toBeEmptyDOMElement();
    };
    await user.click(button("새 터미널"));
    await user.click(screen.getByRole("menuitem", { name: "가상 머신 열기…" }));
    await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), ssh.id);
    await screen.findByRole("button", { name: "Ubuntu 열기" });
    for (const name of ["Ubuntu", "Windows", "Ubuntu"]) {
      await open(name);
      await user.click(screen.getByRole("tab", { name: "가상 머신" }));
    }
    expect(within(screen.getByRole("tablist", { name: "터미널 세션" })).getAllByRole("tab")).toHaveLength(3);
    const queries = calls.filter(({ path }) => path.endsWith("/vms/status"));
    expect(queries).toHaveLength(1);
    expect(queries[0]?.search).toBe("?environment_id=ssh%3Alab&target_version=version");
    await user.click(screen.getByRole("tab", { name: "VM Ubuntu" }));
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "VM Windows" })).toHaveFocus();
    await user.keyboard("{Delete}");
    expect(screen.getByRole("tab", { name: "VM Ubuntu" })).toHaveFocus();
    await user.click(button("VM Ubuntu 닫기"));
    expect(within(screen.getByRole("tablist", { name: "터미널 세션" })).getAllByRole("tab")).toHaveLength(1);
    expect(screen.getByTestId("xterm-t1")).toBe(original);
    expect(screen.getByTestId("active-session")).toHaveTextContent("t1");
    await open("Ubuntu");
    await user.click(screen.getByRole("tab", { name: "가상 머신" }));
    await open("Windows");
    expect(calls.filter(({ method, path }) => method !== "GET" && path.includes("/vms/"))).toEqual([]);
    await user.click(button("정상 종료"));
    expect(await screen.findByText(/종료 신호를 보냈습니다/)).toBeVisible();
    expect(calls.find(({ path }) => path.endsWith("/vms/power"))?.body).toEqual({
      environment_id: ssh.id, target_version: "version", vm_id: "Windows-run", action: "shutdown",
    });
    await user.click(button("새 터미널"));
    await user.click(screen.getByRole("menuitem", { name: "새 가상 머신…" }));
    expect(await screen.findByRole("dialog", { name: "VM 만들기" })).toBeVisible();
  });

  it("offers only closing the tab for an exited VM serial console", async () => {
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "GET /api/studio/terminals": [terminalFixture({ vm_id: "vm1", status: "exited", title: "게스트" })],
      }),
    });
    expect(await screen.findByText(/시리얼 콘솔 연결이 종료되었습니다/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "같은 환경으로 새 터미널" })).not.toBeInTheDocument();
  });

  it("reuses the same terminal view and only reruns its ready artifact", async () => {
    const user = userEvent.setup();
    let release: () => void = () => {};
    const pending = new Promise<void>((resolve) => { release = resolve; });
    const first = terminalFixture({
      ...passed, status: "running", exit_code: null, artifact_rerun: "same_tab", artifact_ready: true,
      state_version: 4,
      artifact_run: { id: "run-1", source: "artifact", status: "completed", exit_code: 0 },
    });
    const { calls } = renderStudio(<TerminalWorkspace />, {
      routes: artifactRoutes({
        "GET /api/studio/terminals": [shell, first, running, otherWorkspace],
        "POST /api/studio/terminals/a-ok/rerun": async () => {
          await pending;
          return { ...first, state_version: 6, artifact_run: { id: "run-2", source: "artifact", status: "completed", exit_code: 7 } };
        },
      }),
    });
    await user.click(await screen.findByRole("tab", { name: /내 이름/ }));
    const xterm = screen.getByTestId("xterm-a-ok");
    const sibling = screen.getByTestId(`xterm-${running.id}`);
    const outsideWorkspace = screen.getByTestId("xterm-t3");
    const button = screen.getByRole("button", { name: "다시 실행" });
    await user.click(button);
    await user.dblClick(button);
    expect(button).toBeDisabled();
    await act(async () => release());
    expect(await screen.findByText("7", { selector: "code" })).toBeVisible();
    expect(screen.getByText("7", { selector: "code" }).closest('[role="status"]')).toHaveTextContent("실행 종료 · 종료 코드 7");
    expect(screen.getByRole("tab", { name: /내 이름/, selected: true })).toBeInTheDocument();
    expect(screen.getByTestId("xterm-a-ok")).toBe(xterm);
    expect(screen.getByTestId(`xterm-${running.id}`)).toBe(sibling);
    expect(screen.getByTestId("xterm-t3")).toBe(outsideWorkspace);
    expect(screen.queryByRole("region", { name: "허용 디스크 관리" })).not.toBeInTheDocument();
    expect(calls.filter(({ method }) => method === "POST" || method === "DELETE")
      .map(({ path }) => path)).toEqual(["/api/studio/terminals/a-ok/rerun"]);
  });

  it("shows an unknown remote result and a new-tab action after SSH disconnects", async () => {
    const disconnected = terminalFixture({ ...passed, environment: ssh, exit_code: 255, artifact_rerun: "new_tab" });
    renderStudio(<TerminalWorkspace />, { routes: artifactRoutes({ "GET /api/studio/terminals": [disconnected] }) });
    const action = await screen.findByRole("button", { name: "새 탭에서 다시 실행" });
    const status = screen.getByRole("status", { name: "" });
    expect(status).toHaveTextContent("원격 실행 결과 확인 불가");
    expect(within(status).queryByText("255")).not.toBeInTheDocument();
    expect(action).toBeEnabled();
  });

  it("re-runs the artifact in the same workspace in a new tab that replaces the finished one", async () => {
    const user = userEvent.setup();
    const bodies: unknown[] = [];
    const { calls } = renderStudio(<TerminalWorkspace />, {
      routes: artifactRoutes({
        "DELETE /api/studio/terminals/a-ok": () => new Response(null, { status: 204 }),
        "POST /api/studio/projects/p1/artifacts/a1/run": ({ body }: { body: unknown }) => {
          bodies.push(body);
          return { ...passed, id: "a-again", title: "smart-log", status: "running", exit_code: null };
        },
      }),
    });
    await user.click(await screen.findByRole("tab", { name: /내 이름/ }));
    const bar = screen.getByRole("status", { name: "" });
    expect(within(bar).getByRole("button", { name: "탭 닫기" }).textContent).toBe("");
    expect(within(bar).queryByRole("button", { name: "같은 환경으로 새 터미널" })).not.toBeInTheDocument();
    await user.click(within(bar).getByRole("button", { name: "새 탭에서 다시 실행" }));

    await waitFor(() => expect(bodies).toEqual([{ workspace_id: "w1" }]));
    expect(await screen.findByRole("tab", { name: /smart-log/, selected: true })).toBeInTheDocument();
    // The exited tab whose row was clicked closes once the new run started.
    await waitFor(() => expect(screen.queryByRole("tab", { name: /내 이름/ })).not.toBeInTheDocument());
    const deletes = calls.filter((call) => call.method === "DELETE").map((call) => call.path);
    expect(deletes).toEqual(["/api/studio/terminals/a-ok"]);
    const runIndex = calls.findIndex((call) => call.path.endsWith("/a1/run"));
    const deleteIndex = calls.findIndex((call) => call.method === "DELETE");
    expect(runIndex).toBeLessThan(deleteIndex);
  });

  it("keeps 다시 실행 busy while its run request is in flight, so repeated clicks run once", async () => {
    const user = userEvent.setup();
    let release: () => void = () => {};
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    let runs = 0;
    renderStudio(<TerminalWorkspace />, {
      routes: artifactRoutes({
        "DELETE /api/studio/terminals/a-ok": () => new Response(null, { status: 204 }),
        "POST /api/studio/projects/p1/artifacts/a1/run": async () => {
          runs += 1;
          await pending;
          return { ...passed, id: "a-again", title: "smart-log", status: "running", exit_code: null };
        },
      }),
    });
    await user.click(await screen.findByRole("tab", { name: /내 이름/ }));
    const button = screen.getByRole("button", { name: "새 탭에서 다시 실행" });
    await user.click(button);
    await waitFor(() => expect(button).toBeDisabled());
    expect(button).toHaveAttribute("aria-busy", "true");
    await user.click(button);
    await user.dblClick(button);
    await act(async () => release());
    expect(await screen.findByRole("tab", { name: /smart-log/, selected: true })).toBeInTheDocument();
    expect(runs).toBe(1);
  });

  it("says so when the artifact was deleted", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, {
      routes: artifactRoutes({
        "GET /api/studio/projects/p1/artifacts": [],
        "POST /api/studio/projects/p1/artifacts/a1/run": () =>
          jsonResponse({ error: { code: "not_found", message: "실행 파일을 찾을 수 없습니다" } }, 404),
      }),
    });
    await user.click(await screen.findByRole("tab", { name: /내 이름/ }));
    await user.click(screen.getByRole("button", { name: "새 탭에서 다시 실행" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("실행 파일을 실행하지 못했습니다: 실행 파일을 찾을 수 없습니다");
    // A failed run keeps the finished tab and its output.
    expect(screen.getByRole("tab", { name: /내 이름/ })).toBeInTheDocument();
  });

  it("leaves the old tab when it is running again by the time the new run started", async () => {
    const user = userEvent.setup();
    let release: () => void = () => {};
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    let list: Terminal[] = [shell, passed];
    const { calls } = renderStudio(<TerminalWorkspace />, {
      routes: artifactRoutes({
        "GET /api/studio/terminals": () => list,
        "POST /api/studio/projects/p1/artifacts/a1/run": async () => {
          await pending;
          return { ...passed, id: "a-again", title: "smart-log", status: "running", exit_code: null };
        },
      }),
    });
    await user.click(await screen.findByRole("tab", { name: /내 이름/ }));
    await user.click(screen.getByRole("button", { name: "새 탭에서 다시 실행" }));
    // A list refresh says the old terminal runs before the run answers.
    list = [shell, { ...passed, status: "running", exit_code: null }];
    const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"));
    if (!events) throw new Error("events socket missing");
    act(() => events.open());
    await waitFor(() => expect(screen.getByRole("tab", { name: /내 이름/ }).querySelector(".ss-tab__exit")).toBeNull());
    await act(async () => release());
    expect(await screen.findByRole("tab", { name: /smart-log/, selected: true })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /내 이름/ })).toBeInTheDocument();
    expect(calls.some((call) => call.method === "DELETE")).toBe(false);
  });
});
