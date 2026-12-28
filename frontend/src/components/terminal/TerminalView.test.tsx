import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Terminal as FakeXTerm } from "../../test/fakeXterm";
import {
  environmentFixture,
  FakeWebSocket,
  projectFixture,
  renderStudio,
  terminalFixture,
  workspaceFixture,
} from "../../test/harness";
import { SshDiskQueryDialog } from "./SshDiskQueryDialog";
import { TerminalView } from "./TerminalView";
import { TerminalWorkspace } from "./TerminalWorkspace";

vi.mock("@xterm/xterm", () => import("../../test/fakeXterm"));
vi.mock("@xterm/addon-fit", () => import("../../test/fakeXterm"));
vi.mock("@xterm/addon-web-links", () => import("../../test/fakeXterm"));

function terminalSocket(terminalId: string): FakeWebSocket {
  const sockets = FakeWebSocket.instances.filter((socket) => socket.url.endsWith(`/terminals/${terminalId}/ws`));
  const socket = sockets[sockets.length - 1];
  if (!socket) throw new Error(`no socket for ${terminalId}`);
  return socket;
}

function sentInput(socket: FakeWebSocket): string[] {
  return socket
    .sentMessages()
    .filter((message): message is { type: "input"; data: string } => (message as { type: string }).type === "input")
    .map((message) => message.data);
}

beforeEach(() => {
  FakeWebSocket.reset();
  FakeXTerm.reset();
});

it("starts one SSH query in StrictMode and only offers retry after a real close", async () => {
  const target = environmentFixture({ id: "ssh:lab", kind: "ssh", location: "remote", connection_version: "old" });
  const finished = vi.fn();
  renderStudio(<SshDiskQueryDialog target={target} onClose={vi.fn()} onFinished={finished} />,
    { routes: {}, reactStrictMode: true });
  await act(async () => {});
  expect(FakeXTerm.instances.map((term) => term.disposed)).toEqual([true, false]);
  const queries = () => FakeWebSocket.instances.filter((item) => item.url.endsWith("/disks/ssh/ws?connection_version=old"));
  expect(queries()).toHaveLength(1);
  expect(screen.queryByRole("status")).toBeNull();
  const socket = queries()[0]!;
  vi.useFakeTimers();
  try {
    act(() => {
      socket.open();
      socket.drop(1006);
      vi.advanceTimersByTime(10_000);
    });
    expect(queries()).toHaveLength(1);
    expect(screen.getByRole("status")).toHaveTextContent("목록에서 다시 시도하세요");
    expect(finished).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
  }
});

describe("TerminalView replay", () => {
  const terminal = terminalFixture();

  function renderView(querySocketUrl?: string) {
    const onOutput = vi.fn();
    renderStudio(
      <TerminalView
        terminal={terminal}
        querySocketUrl={querySocketUrl}
        active
        focusRequest={0}
        fontSize={13}
        theme="dark"
        onState={vi.fn()}
        onOutput={onOutput}
        onConnectionChange={vi.fn()}
        onSize={vi.fn()}
      />,
      { routes: {} },
    );
    return { onOutput, xterm: FakeXTerm.last(), get socket() { return terminalSocket(terminal.id); } };
  }

  it.each([false, true])("reserves navigation keys only for the SSH query dialog (query=%s)", (query) => {
    const { xterm } = renderView(query ? `ws://localhost/terminals/${terminal.id}/ws` : undefined);
    for (const key of ["Tab", "Escape"]) {
      expect(xterm.keyHandler?.(new KeyboardEvent("keydown", { key }))).toBe(!query);
    }
    expect(xterm.keyHandler?.(new KeyboardEvent("keydown", { key: "Enter" }))).toBe(true);
  });

  it("drops xterm's answers to queries in the replayed scrollback but not keystrokes or live answers", () => {
    const { xterm, socket, onOutput } = renderView();
    act(() => socket.open());
    // The reset goes through the write queue (in-band RIS), not the immediate reset() API.
    expect(xterm.writes).toEqual(["\x1bc"]);
    expect(xterm.resets).toBe(0);

    act(() => {
      socket.receive({ type: "state", terminal });
      socket.receive({ type: "output", data: "PS> vim\r\n\x1b[?2004$p" });
    });
    expect(xterm.writes).toEqual(["\x1bc", "PS> vim\r\n\x1b[?2004$p"]);
    expect(onOutput).not.toHaveBeenCalled();

    // Parsing the replay makes xterm answer the DECRQM query left in it: not for the shell.
    xterm.emitData("\x1b[?2004;2$y");
    xterm.emitData("\x1bP1$r0m\x1b\\");
    // The user typing meanwhile is not dropped.
    xterm.emitData("l");
    expect(sentInput(socket)).toEqual(["l"]);

    // Once the replay is parsed, answers are for live queries again (ConPTY's cursor query).
    xterm.parse();
    act(() => socket.receive({ type: "output", data: "\x1b[6n" }));
    xterm.emitData("\x1b[3;5R");
    expect(sentInput(socket)).toEqual(["l", "\x1b[3;5R"]);
  });

  it("resets in-band again on every reconnect", () => {
    vi.useFakeTimers();
    try {
      const { xterm, socket } = renderView();
      act(() => {
        socket.open();
        socket.receive({ type: "state", terminal });
        socket.receive({ type: "output", data: "one" });
      });
      xterm.parse();
      act(() => {
        socket.drop(1013);
        vi.advanceTimersByTime(1_000);
      });
      const second = terminalSocket(terminal.id);
      expect(second).not.toBe(socket);
      act(() => {
        second.open();
        second.receive({ type: "state", terminal });
        second.receive({ type: "output", data: "one" });
      });
      expect(xterm.writes).toEqual(["\x1bc", "one", "\x1bc", "one"]);
      // A reply produced while the second replay is parsed is dropped like the first time.
      xterm.emitData("\x1b[?1;2c");
      expect(sentInput(second)).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("TerminalView session check", () => {
  it("ends the session when a REST check after failed handshakes answers 401", async () => {
    vi.useFakeTimers();
    try {
      const { session, calls } = renderStudio(
        <TerminalView
          terminal={terminalFixture()}
          active
          focusRequest={0}
          fontSize={13}
          theme="dark"
          onState={vi.fn()}
          onOutput={vi.fn()}
          onConnectionChange={vi.fn()}
          onSize={vi.fn()}
        />,
        {
          routes: {
            "GET /api/studio/bootstrap": () =>
              new Response(JSON.stringify({ error: { code: "unauthenticated", message: "x" } }), { status: 401 }),
          },
        },
      );
      // The server refuses the handshake; the browser only reports 1006.
      const first = terminalSocket("t1");
      act(() => first.drop(1006));
      act(() => vi.advanceTimersByTime(1_000)); // the first retry (500 ms ± jitter)
      const second = terminalSocket("t1");
      expect(second).not.toBe(first);
      act(() => second.drop(1006));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(calls.filter((call) => call.path === "/api/studio/bootstrap")).toHaveLength(1);
      expect(session.reason()).toBe("expired");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("TerminalWorkspace focus", () => {
  beforeEach(() => {
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
  });

  it("uses an English password field for each SSH challenge and restores normal IME input", async () => {
    const user = userEvent.setup();
    const environment = environmentFixture({ id: "ssh:a", kind: "ssh", location: "remote", shared_login: true, detail: "qa@lab:2022" });
    const terminal = terminalFixture({ title: "login", environment });
    renderStudio(<TerminalWorkspace />, { routes: {
      "GET /api/studio/projects": [projectFixture()],
      "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
      "GET /api/studio/environments": [environment],
      "GET /api/studio/terminals": [terminal],
    } });
    await user.click(await screen.findByRole("tab", { name: /login/ }));
    const socket = terminalSocket(terminal.id);
    const xterm = FakeXTerm.last();
    act(() => socket.open());
    const challenge = (ssh_password_attempt: number | null) => act(() => {
      socket.receive({ type: "state", terminal: { ...terminal, ssh_password_attempt, ssh_password_can_save: ssh_password_attempt === 2 } });
    });
    challenge(1);
    const first = screen.getByLabelText("SSH 비밀번호 (1/5)");
    expect(first.closest("form")).toHaveTextContent("qa@lab:2022");
    expect(first).toHaveFocus();
    expect(first).toHaveAttribute("type", "password");
    expect(first).toHaveAttribute("lang", "en");
    fireEvent.keyDown(first, { key: "Process", code: "KeyG" });
    fireEvent.keyDown(first, { key: "Process", code: "KeyK", shiftKey: true });
    await user.keyboard("{Enter}{Enter}");
    expect(first).toHaveValue("");
    challenge(2);
    const next = screen.getByLabelText("SSH 비밀번호 (2/5)");
    expect(next).toHaveFocus();
    expect(next).toHaveValue("");
    await user.paste("붙여넣기");
    await user.click(screen.getByLabelText("비밀번호 저장"));
    await user.click(screen.getByRole("button", { name: "연결" }));
    expect(socket.sentMessages().filter((message) => (message as { type: string }).type === "ssh_password")).toEqual([
      { type: "ssh_password", attempt: 1, data: "gK" },
      { type: "ssh_password", attempt: 2, data: "붙여넣기", remember: true },
    ]);
    expect(sentInput(socket)).toEqual([]);
    challenge(null);
    expect(xterm.textarea).toHaveFocus();
    xterm.emitData("한글");
    expect(sentInput(socket)).toEqual(["한글"]);
  });

  it("keeps one live SSH socket and xterm while a command prints across host switches", async () => {
    const user = userEvent.setup();
    const environment = environmentFixture({ id: "ssh:a", kind: "ssh", location: "remote", label: "Lab A" });
    const terminal = terminalFixture({ title: "running", environment, controller: "agent", agent_command: "make" });
    renderStudio(<TerminalWorkspace />, { routes: {
      "GET /api/studio/projects": [projectFixture()],
      "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
      "GET /api/studio/environments": [{ ...environment, id: "ssh:b", label: "Lab B" }, environment],
      "GET /api/studio/terminals": [terminal],
    } });
    await screen.findByRole("tab", { name: /running/ });
    const socket = terminalSocket(terminal.id);
    const xterm = FakeXTerm.last();
    act(() => {
      socket.open();
      socket.receive({ type: "state", terminal });
      socket.receive({ type: "output", data: "start\r\n" });
    });
    expect(screen.getByRole("button", { name: /Lab A/ })).toHaveAttribute("aria-pressed", "true");
    await user.click(screen.getByRole("button", { name: /Lab B/ }));
    expect(screen.queryByRole("status", { name: "에이전트 실행 중" })).toBeNull();
    act(() => socket.receive({ type: "output", data: "working\r\n" }));
    await user.click(screen.getByRole("button", { name: /Lab A/ }));
    expect(screen.getByRole("status", { name: "에이전트 실행 중" })).toHaveTextContent("make");
    act(() => socket.receive({ type: "output", data: "done\r\n" }));
    expect(terminalSocket(terminal.id)).toBe(socket);
    expect(socket.readyState).toBe(1);
    expect(FakeXTerm.instances).toHaveLength(1);
    expect(xterm.disposed).toBe(false);
    expect(xterm.writes).toEqual(["\x1bc", "start\r\n", "working\r\n", "done\r\n"]);
    expect(sentInput(socket)).toEqual([]);
  });

  it("keeps focus on the tab strip while arrow keys switch tabs; Enter or a click moves it into the terminal", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
        "GET /api/studio/terminals": [
          terminalFixture({ id: "t1", title: "PowerShell" }),
          terminalFixture({ id: "t2", title: "Ubuntu" }),
        ],
      },
    });
    const first = await screen.findByRole("tab", { name: /PowerShell/ });
    const second = screen.getByRole("tab", { name: /Ubuntu/ });
    const input = (terminalId: string) =>
      within(document.getElementById(`ss-terminal-panel-${terminalId}`)!).getByLabelText("Terminal input");

    // A click asks for the terminal's focus.
    await user.click(second);
    await waitFor(() => expect(input("t2")).toHaveFocus());

    // Back on the tab strip, arrows show the other terminal without moving focus into it (it would
    // type the following keys into the shell).
    act(() => second.focus());
    await user.keyboard("{ArrowLeft}");
    expect(first).toHaveAttribute("aria-selected", "true");
    expect(first).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(second).toHaveAttribute("aria-selected", "true");
    expect(second).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(first).toHaveFocus();

    // Enter is the explicit request.
    await user.keyboard("{Enter}");
    await waitFor(() => expect(input("t1")).toHaveFocus());
  });
});
