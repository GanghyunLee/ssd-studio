import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Terminal } from "../../api";
import {
  environmentFixture,
  FakeWebSocket,
  jsonResponse,
  projectFixture,
  renderStudio,
  terminalFixture,
  workspaceFixture,
} from "../../test/harness";
import { TerminalWorkspace } from "./TerminalWorkspace";

// The terminal socket's `state` frames reach the workspace through TerminalView's `onState`; the
// double keeps that callback so a test can play a frame.
const onStateByTerminal = new Map<string, (terminal: Terminal) => void>();
vi.mock("./TerminalView", () => ({
  TerminalView: ({ terminal, onState }: { terminal: Terminal; onState: (terminal: Terminal) => void }) => {
    onStateByTerminal.set(terminal.id, onState);
    return <div data-testid={`xterm-${terminal.id}`} />;
  },
}));

const rig = environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu", role: "test" });
const devShell = terminalFixture({ id: "t1", title: "PowerShell" });
const testShell = terminalFixture({
  id: "t2",
  title: "rig",
  environment: rig,
  test_devices: ["/dev/nvme1n1"],
  test_devices_version: 1,
});

function routes(overrides: Record<string, unknown> = {}) {
  return {
    "GET /api/studio/projects": [projectFixture()],
    "GET /api/studio/projects/p1/workspaces": [workspaceFixture()],
    "GET /api/studio/terminals": [devShell, testShell],
    "GET /api/studio/environments": [environmentFixture(), rig],
    ...overrides,
  };
}

function eventsSocket(): FakeWebSocket {
  const socket = FakeWebSocket.instances.find((item) => item.url.endsWith("/api/studio/events"));
  if (!socket) throw new Error("events socket missing");
  return socket;
}

describe("test SSD designation", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    onStateByTerminal.clear();
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
  });

  it("marks each tab with its environment role", async () => {
    renderStudio(<TerminalWorkspace />, { routes: routes() });

    const devTab = await screen.findByRole("tab", { name: /PowerShell/ });
    const testTab = screen.getByRole("tab", { name: /rig/ });
    expect(devTab).toHaveTextContent("개발");
    expect(testTab).toHaveTextContent("테스트");
    expect(testTab).toHaveAccessibleName("rig, WSL, 테스트 PC");
    expect(testTab.title).toContain("테스트 SSD: /dev/nvme1n1");
  });

  it("shows no test-SSD list in a development terminal", async () => {
    renderStudio(<TerminalWorkspace />, { routes: routes() });
    await screen.findByRole("tab", { name: /PowerShell/, selected: true });
    expect(screen.queryByRole("region", { name: "테스트 SSD" })).not.toBeInTheDocument();
    const devLayer = screen.getByTestId("xterm-t1").closest(".ss-terminal-layer")!;
    expect(devLayer.querySelector(".ss-test-devices")).toBeNull();
  });

  it("adds and removes test SSDs by replacing the whole list, with the safety notice", async () => {
    const user = userEvent.setup();
    const puts: unknown[] = [];
    let devices = ["/dev/nvme1n1"];
    let version = 1;
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "PUT /api/studio/terminals/t2/test-devices": ({ body }: { body: unknown }) => {
          puts.push(body);
          devices = (body as { devices: string[] }).devices.map((device) => device.trim());
          version += 1;
          return { ...testShell, test_devices: devices, test_devices_version: version };
        },
      }),
    });

    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    const bar = screen.getByRole("region", { name: "테스트 SSD" });
    expect(bar).toHaveTextContent("에이전트가 지정한 장치에 대한 위험 작업");
    expect(bar).toHaveTextContent("묻지 않고 실행할 수 있습니다");
    expect(bar).toHaveTextContent("재접속하거나 새 터미널을 열면 지정이 지워집니다");
    expect(within(bar).getByRole("list", { name: "지정한 테스트 SSD" })).toHaveTextContent("/dev/nvme1n1");

    const input = within(bar).getByRole("textbox", { name: "테스트 SSD 장치 경로" });
    await user.type(input, "  \\\\.\\PhysicalDrive2 ");
    await user.click(within(bar).getByRole("button", { name: "추가" }));
    await waitFor(() =>
      expect(puts).toEqual([{ devices: ["/dev/nvme1n1", "\\\\.\\PhysicalDrive2"], version: 1 }]),
    );
    expect(await within(bar).findByText("\\\\.\\PhysicalDrive2")).toBeInTheDocument();
    expect(input).toHaveValue("");

    await user.click(within(bar).getByRole("button", { name: "/dev/nvme1n1 지정 해제" }));
    await waitFor(() => expect(puts).toHaveLength(2));
    expect(puts[1]).toEqual({ devices: ["\\\\.\\PhysicalDrive2"], version: 2 });
    await waitFor(() => expect(within(bar).queryByText("/dev/nvme1n1")).not.toBeInTheDocument());
  });

  it("reports a refused change and keeps what was typed", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "PUT /api/studio/terminals/t2/test-devices": () =>
          jsonResponse({ error: { code: "environment_not_test", message: "테스트 PC 환경이 아닙니다" } }, 409),
      }),
    });

    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    const bar = screen.getByRole("region", { name: "테스트 SSD" });
    const input = within(bar).getByRole("textbox", { name: "테스트 SSD 장치 경로" });
    await user.type(input, "disk:2");
    await user.click(within(bar).getByRole("button", { name: "추가" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("테스트 SSD 지정을 바꾸지 못했습니다: 테스트 PC 환경이 아닙니다");
    expect(input).toHaveValue("disk:2");
  });

  it("refetches and says so when the list on screen was stale", async () => {
    const user = userEvent.setup();
    // The server cleared the list (e.g. container hop) after the screen loaded it.
    let listed = [devShell, testShell];
    const puts: unknown[] = [];
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "GET /api/studio/terminals": () => listed,
        "PUT /api/studio/terminals/t2/test-devices": ({ body }: { body: unknown }) => {
          puts.push(body);
          listed = [devShell, { ...testShell, test_devices: [], test_devices_version: 2 }];
          return jsonResponse({ error: { code: "test_devices_changed", message: "바뀌었다" } }, 409);
        },
      }),
    });

    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    const bar = screen.getByRole("region", { name: "테스트 SSD" });
    const input = within(bar).getByRole("textbox", { name: "테스트 SSD 장치 경로" });
    await user.type(input, "/dev/sdb");
    await user.click(within(bar).getByRole("button", { name: "추가" }));
    expect(await screen.findByText(/그사이 테스트 SSD 지정이 바뀌어 반영하지 않았습니다/)).toHaveTextContent("'rig' 터미널");
    expect(puts).toEqual([{ devices: ["/dev/nvme1n1", "/dev/sdb"], version: 1 }]);
    // The stale device is gone from the screen (refetched), what was typed stays for a retry.
    await waitFor(() => expect(within(bar).queryByText("/dev/nvme1n1")).not.toBeInTheDocument());
    expect(within(bar).getByText("지정한 장치 없음")).toBeInTheDocument();
    expect(input).toHaveValue("/dev/sdb");
  });

  it("does not let an exited terminal's list be edited", async () => {
    const exited = { ...testShell, status: "exited" as const, exit_code: 0 };
    renderStudio(<TerminalWorkspace />, { routes: routes({ "GET /api/studio/terminals": [devShell, exited] }) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    const bar = screen.getByRole("region", { name: "테스트 SSD" });
    expect(within(bar).queryByRole("textbox")).not.toBeInTheDocument();
    expect(within(bar).getByText("종료된 터미널은 지정을 바꿀 수 없습니다")).toBeInTheDocument();
    expect(within(bar).getByRole("button", { name: "/dev/nvme1n1 지정 해제" })).toBeDisabled();
  });

  it("empties the list when a terminal state frame clears it", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, { routes: routes() });
    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    const bar = screen.getByRole("region", { name: "테스트 SSD" });
    expect(within(bar).getByText("/dev/nvme1n1")).toBeInTheDocument();

    act(() => onStateByTerminal.get("t2")!({ ...testShell, test_devices: [] }));
    expect(within(bar).queryByText("/dev/nvme1n1")).not.toBeInTheDocument();
    expect(within(bar).getByText("지정한 장치 없음")).toBeInTheDocument();
  });

  it("hides the list once the environment becomes a development PC", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, { routes: routes() });
    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    expect(screen.getByRole("region", { name: "테스트 SSD" })).toBeInTheDocument();

    act(() => onStateByTerminal.get("t2")!({ ...testShell, environment: { ...rig, role: "dev" }, test_devices: [] }));
    expect(screen.queryByRole("region", { name: "테스트 SSD" })).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /rig/ })).toHaveTextContent("개발");
  });

  it("says why the server cleared the designation and refetches the list", async () => {
    const user = userEvent.setup();
    let list: Terminal[] = [devShell, testShell];
    renderStudio(<TerminalWorkspace />, { routes: routes({ "GET /api/studio/terminals": () => list }) });
    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    const bar = screen.getByRole("region", { name: "테스트 SSD" });
    act(() => eventsSocket().open());

    list = [devShell, { ...testShell, test_devices: [] }];
    act(() => eventsSocket().receive({ type: "test_devices_cleared", terminal_id: "t2", reason: "container_hop" }));
    expect(
      await screen.findByText("'rig' 터미널: 에이전트가 컨테이너·VM 셸로 들어가 테스트 SSD 지정을 지웠습니다"),
    ).toBeInTheDocument();
    await waitFor(() => expect(within(bar).getByText("지정한 장치 없음")).toBeInTheDocument());
  });
});
