import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Disk, DiskInventory, EnvironmentKind, Terminal } from "../../api";
import {
  environmentFixture,
  FakeWebSocket,
  type FetchCall,
  jsonResponse,
  projectFixture,
  renderStudio,
  terminalFixture,
  workspaceFixture,
} from "../../test/harness";
import { TerminalWorkspace } from "./TerminalWorkspace";
import { groupDisks } from "./diskGroups";
import { diskChanges } from "./diskChanges";

// The terminal socket's `state` frames reach the workspace through TerminalView's `onState`; the
// double keeps that callback so a test can play a frame.
const onStateByTerminal = new Map<string, (terminal: Terminal) => void>();
vi.mock("./TerminalView", () => ({
  TerminalView: ({ terminal, onState, querySocketUrl }: {
    terminal: Terminal; onState: (terminal: Terminal) => void; querySocketUrl?: string;
  }) => {
    onStateByTerminal.set(terminal.id, onState);
    return <div data-testid={`xterm-${terminal.id}`} data-query-url={querySocketUrl} />;
  },
}));

const rig = environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" });
const devShell = terminalFixture({ id: "t1", title: "PowerShell", disk_allowlist_enabled: true });
const testShell = terminalFixture({
  id: "t2",
  disk_allowlist_enabled: true,
  title: "rig",
  environment: rig,
  test_devices: ["/dev/nvme1n1"],
  test_devices_version: 1,
  require_disk_inventory: false,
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

  it("starts collapsed and toggles the optional restriction using the latest version", async () => {
    const user = userEvent.setup();
    const puts: unknown[] = [];
    const shell = terminalFixture({ id: "t1" });
    renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [shell],
      "PUT /api/studio/terminals/t1/test-devices": ({ body }: FetchCall) => {
        puts.push(body);
        return { ...shell, disk_allowlist_enabled: puts.length === 1, test_devices_version: puts.length };
      },
    }) });
    await user.click(await screen.findByRole("button", { name: "허용 디스크" }));
    const toggle = await screen.findByRole("switch", { name: "허용 디스크 사용" });
    expect(toggle).not.toBeChecked();
    expect(screen.queryByRole("region", { name: "허용 디스크 관리" })).not.toBeInTheDocument();
    await user.click(toggle);
    expect(await screen.findByRole("switch", { name: "디스크 목록 확인" })).not.toBeChecked();
    expect(screen.getByRole("textbox", { name: "허용 디스크 경로" })).toBeEnabled();
    await user.click(toggle);
    await waitFor(() => expect(toggle).not.toBeChecked());
    expect(puts).toEqual([
      { devices: [], version: 0, disk_allowlist_enabled: true },
      { devices: [], version: 1, disk_allowlist_enabled: false },
    ]);
  });

  it("distinguishes saved device paths from an active restriction before re-enabling it", async () => {
    const user = userEvent.setup();
    const { calls } = renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [{ ...testShell, disk_allowlist_enabled: false }],
    }) });
    await user.click(await screen.findByRole("button", { name: "허용 디스크" }));
    expect(screen.getByRole("switch", { name: "허용 디스크 사용" })).not.toBeChecked();
    expect(screen.getByText(/다시 켜면 적용/)).toHaveTextContent("/dev/nvme1n1");
    const warning = screen.getByText(/시스템 디스크로 확인된 장치에만/);
    expect(warning).toBeVisible();
    expect(warning).toHaveTextContent("미확인 장치 작업은 승인 없이 실행될 수 있습니다.");
    expect(calls.some(({ method }) => method === "PUT")).toBe(false);
  });

  it("keeps the inventory switch and direct entry tied to the active shell", async () => {
    const user = userEvent.setup();
    const puts: unknown[] = [];
    renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [{ ...devShell, require_disk_inventory: true }, { ...testShell, require_disk_inventory: true }],
      "PUT /api/studio/terminals/t1/test-devices": ({ body }: { body: unknown }) => {
        puts.push(body);
        return { ...devShell, require_disk_inventory: false, test_devices_version: 1 };
      },
    }) });
    const dock = within(await screen.findByRole("region", { name: "터미널 도크" }));
    expect(dock.getByRole("group", { name: "대상 터미널" })).toHaveTextContent("PowerShell");
    expect(dock.getByRole("group", { name: "대상 터미널" })).toHaveTextContent("devbox");
    const toggle = await dock.findByRole("switch", { name: "디스크 목록 확인" });
    expect(toggle).toBeChecked();
    expect(dock.queryByRole("textbox", { name: "허용 디스크 경로" })).not.toBeInTheDocument();
    await user.click(toggle);
    expect(await dock.findByRole("textbox", { name: "허용 디스크 경로" })).toBeInTheDocument();
    expect(puts).toEqual([{ devices: [], version: 0, require_disk_inventory: false }]);

    await user.click(screen.getByRole("tab", { name: /rig/ }));
    expect(dock.getByRole("group", { name: "대상 터미널" })).toHaveTextContent("rig");
    expect(dock.getByRole("switch", { name: "디스크 목록 확인" })).toBeChecked();
    expect(dock.queryByRole("textbox", { name: "허용 디스크 경로" })).not.toBeInTheDocument();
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
    const bar = screen.getByRole("region", { name: "허용 디스크 관리" });
    expect(bar).toHaveTextContent("직접 입력한 경로도 허용합니다");
    expect(within(bar).getByRole("list", { name: "사용자가 허용한 디스크" })).toHaveTextContent("/dev/nvme1n1");

    const input = within(bar).getByRole("textbox", { name: "허용 디스크 경로" });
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
          jsonResponse({ error: { code: "conflict", message: "지정을 저장할 수 없습니다" } }, 409),
      }),
    });

    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    const bar = screen.getByRole("region", { name: "허용 디스크 관리" });
    const input = within(bar).getByRole("textbox", { name: "허용 디스크 경로" });
    await user.type(input, "disk:2");
    await user.click(within(bar).getByRole("button", { name: "추가" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("허용 디스크 설정을 바꾸지 못했습니다: 지정을 저장할 수 없습니다");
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
    const bar = screen.getByRole("region", { name: "허용 디스크 관리" });
    const input = within(bar).getByRole("textbox", { name: "허용 디스크 경로" });
    await user.type(input, "/dev/sdb");
    await user.click(within(bar).getByRole("button", { name: "추가" }));
    expect(await screen.findByText(/그사이 허용 디스크 설정이 바뀌었습니다/)).toHaveTextContent("'rig' 터미널");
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
    expect(screen.queryByRole("region", { name: "허용 디스크 관리" })).not.toBeInTheDocument();
  });

  it("empties the list when a terminal state frame clears it", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, { routes: routes() });
    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    const bar = screen.getByRole("region", { name: "허용 디스크 관리" });
    expect(within(bar).getByText("/dev/nvme1n1")).toBeInTheDocument();

    act(() => onStateByTerminal.get("t2")!({ ...testShell, test_devices: [] }));
    expect(within(bar).queryByText("/dev/nvme1n1")).not.toBeInTheDocument();
    expect(within(bar).getByText("지정한 장치 없음")).toBeInTheDocument();
  });

  it("says why the server cleared the designation and refetches the list", async () => {
    const user = userEvent.setup();
    let list: Terminal[] = [devShell, testShell];
    renderStudio(<TerminalWorkspace />, { routes: routes({ "GET /api/studio/terminals": () => list }) });
    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    const bar = screen.getByRole("region", { name: "허용 디스크 관리" });
    act(() => eventsSocket().open());

    list = [devShell, { ...testShell, test_devices: [] }];
    act(() => eventsSocket().receive({ type: "test_devices_cleared", terminal_id: "t2", reason: "container_hop" }));
    expect(
      await screen.findByText("'rig' 터미널: 에이전트가 컨테이너·VM 셸로 들어가 허용 디스크 지정을 해제했습니다"),
    ).toBeInTheDocument();
    await waitFor(() => expect(within(bar).getByText("지정한 장치 없음")).toBeInTheDocument());
  });
});

const DISKS_PATH = "/api/studio/environments/wsl%3AUbuntu/disks";

function diskFixture(overrides: Partial<Disk> & { path: string }): Disk {
  return {
    number: null,
    model: null,
    serial: null,
    wwn: null,
    size: null,
    bus: null,
    by_id: [],
    aliases: [],
    gitbash_path: null,
    partitions: [],
    nvme: null,
    system: false,
    system_reasons: [],
    ...overrides,
  };
}

function inventoryFixture(overrides: Partial<DiskInventory> = {}): DiskInventory {
  return {
    environment_id: "wsl:Ubuntu",
    machine: "wsl:Ubuntu",
    platform: "linux",
    version: 3,
    fetched_at: "2026-12-20T01:02:03Z",
    disks: [
      diskFixture({
        path: "/dev/sda",
        model: "Virtual Disk",
        size: 274877906944,
        bus: "scsi",
        partitions: [
          { path: "/dev/sda1", number: 1, size: null, fstype: "ext4", mountpoints: ["/"], drive_letter: null, aliases: [], gitbash_path: null },
        ],
        system: true,
        system_reasons: ["`/` ← /dev/sda"],
      }),
      diskFixture({
        path: "/dev/nvme1n1",
        model: "Samsung SSD 990 PRO",
        serial: "S7KX123",
        wwn: "eui.002538b231b4c3a1",
        size: 2000398934016,
        bus: "nvme",
        by_id: ["/dev/disk/by-id/nvme-Samsung_SSD_990_PRO_S7KX123", "/dev/disk/by-id/nvme-eui.0025"],
        partitions: [
          {
            path: "/dev/nvme1n1p1",
            number: 1,
            size: 1000000000,
            fstype: "ext4",
            mountpoints: ["/mnt/t"],
            drive_letter: null,
            aliases: [],
            gitbash_path: null,
          },
        ],
        nvme: {
          subsystem: "nvme-subsys1",
          subsysnqn: "nqn.2014.08.org.nvmexpress:144d",
          controllers: [{ path: "/dev/nvme1", model: "Samsung SSD 990 PRO", serial: "S7KX123", firmware: "4B2QJXD7", transport: "pcie" }],
        },
      }),
      diskFixture({
        path: "/dev/sdb",
        model: "SanDisk Ultra",
        serial: "4C53",
        wwn: "naa.5000c500a1b2c3d4e5f60718293a4b5c",
        size: 64000000000,
        bus: "usb",
      }),
    ],
    stacked: [],
    warnings: [],
    error: null,
    note: "WSL VM의 가상 디스크 목록이다(Windows 물리 디스크가 아니다)",
    ...overrides,
  };
}

describe("disk changes by OS path", () => {
  const a = diskFixture({ path: "/dev/a", wwn: "0xAa", model: "SSD", serial: "123" });
  const b = diskFixture({ path: "/dev/b", wwn: "BB", model: "SSD", serial: "456" });
  function compare(before: Disk[], disks: Disk[]) {
    return diskChanges(inventoryFixture({ disks, previous_success: inventoryFixture({ version: 2, disks: before }) }));
  }

  it("starts silently, ignores metadata and supports an empty successful inventory", () => {
    expect(diskChanges(inventoryFixture()).size).toBe(0);
    expect(compare([a], [{ ...a, system: true, wwn: "aa", serial: null }]).size).toBe(0);
    expect(compare([], [a]).get(a)).toEqual({ kind: "added" });
    expect(compare([a], []).get(a)).toEqual({ kind: "removed" });
    const changed = { ...a, wwn: "cc" };
    expect(compare([a], [changed]).get(changed)).toEqual({ kind: "replaced", before: a, inferred: false });
  });

  it("matches namespaces before paths, including swaps within a multi-controller subsystem", () => {
    const nvme = inventoryFixture().disks[1]!.nvme!;
    const both = { ...nvme, controllers: [...nvme.controllers, { ...nvme.controllers[0]!, path: "/dev/nvme9" }] };
    const ns1 = { ...a, path: "/dev/nvme1n1", nvme: both };
    const ns2 = { ...ns1, path: "/dev/nvme1n2", wwn: "bb" };
    const swapped = [{ ...ns2, path: ns1.path }, { ...ns1, path: ns2.path }];
    expect([...compare([ns1, ns2], swapped).values()]).toEqual([
      { kind: "moved", before: ns2, inferred: false }, { kind: "moved", before: ns1, inferred: false },
    ]);
    const path = { ...ns1, path: "/dev/nvme3n1" };
    const changed = compare([ns1, ns2], [path, ns2, { ...ns1 }]);
    expect([...changed.values()]).toEqual([{ kind: "added" }]);
    expect([...compare([ns1, path], [path]).values()]).toEqual([{ kind: "removed" }]);
  });

  it("distinguishes estimates and refuses to resolve missing or duplicate ids", () => {
    const unknown = { ...a, wwn: null };
    const moved = { ...unknown, path: b.path };
    expect(compare([a], [moved]).get(moved)).toMatchObject({ kind: "moved", inferred: true });
    const replacement = { ...unknown, serial: "new" };
    expect(compare([unknown], [replacement]).get(replacement)).toMatchObject({ kind: "replaced", inferred: true });
    expect(compare([{ ...unknown, serial: "NEW" }], [replacement]).get(replacement))
      .toMatchObject({ kind: "replaced", inferred: true });
    expect(compare([unknown, moved], [replacement, moved]).size).toBe(0);
    expect(compare([{ ...a, wwn: "eui.0000", serial: "unknown" }], [replacement]).size).toBe(0);
    const zero = { ...unknown, wwn: "0000_0000_0000_0000." };
    expect(compare([zero], [{ ...zero, serial: "new" }]).values().next().value)
      .toMatchObject({ kind: "replaced", inferred: true });
    const duplicate = { ...b, wwn: a.wwn };
    expect(compare([a, duplicate], [{ ...b, path: a.path }, duplicate]).size).toBe(0);
    expect([...compare([a, duplicate], [{ ...a, path: "c" }, duplicate]).values()])
      .toEqual([{ kind: "added" }, { kind: "removed" }]);
  });
});

describe("PC disk dashboard", () => {
  beforeEach(() => FakeWebSocket.reset());
  const ssh = environmentFixture({ id: "ssh:lab", kind: "ssh", location: "remote", label: "lab", detail: "qa@lab" });
  const path = "/api/studio/environments/ssh%3Alab/disks";
  const localPath = "/api/studio/environments/powershell/disks";

  it("infers missing topology only when the model and serial have one known subsystem", () => {
    const disk = inventoryFixture().disks[1]!;
    const missing = { ...disk, path: "/dev/nvme2n1", wwn: null, nvme: null };
    const other = { ...disk, path: "/dev/nvme3n1", wwn: null,
      nvme: { subsystem: "nvme-subsys3", subsysnqn: null, controllers: [] } };
    const disks = [disk, missing];
    expect(groupDisks(inventoryFixture({ disks }))).toEqual([{ disks, inferred: true }]);
    expect(groupDisks(inventoryFixture({ disks: [...disks, other] }))).toHaveLength(3);
  });

  it("groups multipath links and matching drive identifiers but never just a model or placeholder", () => {
    const disks = ["a", "b", "c", "d", "e", "f", "g", "h"].map((path, i) => diskFixture({
      path, model: "NVMe", serial: i < 2 ? "S12345" : "0000", wwn: i === 3 || i === 5 ? "0x123" : null,
    }));
    const groups = groupDisks(inventoryFixture({ disks, stacked: [
      { type: "mpath", path: "mpath0", kname_path: "dm-0", aliases: [], parents: ["e", "h"], mountpoints: [] },
    ] }));
    expect(groups.map((g) => g.disks.map((d) => d.path))).toEqual([["a", "b"], ["c"], ["d", "f"], ["e", "h"], ["g"]]);
    expect(groups.map((g) => g.inferred)).toEqual([true, false, false, false, false]);
  });

  it("queries one local shell and registered PCs on demand, keeping the system namespace visible", async () => {
    const user = userEvent.setup();
    const nvme = inventoryFixture().disks[1]!.nvme!;
    const second = { ...nvme.controllers[0]!, path: "/dev/nvme4" };
    const disks = [
      diskFixture({ path: "/dev/nvme1n1", nvme: { ...nvme, controllers: [...nvme.controllers, second] } }),
      diskFixture({ path: "/dev/nvme1n2", nvme, system: true, system_reasons: ["/ ← /dev/nvme1n2p1"] }),
    ];
    const { calls } = renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [],
      "GET /api/studio/environments": [environmentFixture(), environmentFixture({ id: "cmd", kind: "cmd" }), rig, ssh],
      [`GET ${localPath}`]: inventoryFixture({ machine: "local", platform: "windows", note: null,
        disks: [diskFixture({ path: "PhysicalDrive0", system: true,
          system_reasons: ["부팅 디스크(IsBoot, C:)", "시스템 디스크(IsSystem)"] })] }),
      [`GET ${path}`]: inventoryFixture({ machine: ssh.id, note: null, disks }),
    }) });
    const open = await screen.findByRole("button", { name: "PC 통합 대시보드" });
    expect(calls.some((call) => call.path.endsWith("/disks"))).toBe(false);
    await user.click(open);
    const panel = within(await screen.findByRole("dialog", { name: "PC 통합 대시보드" }));
    const localDisk = (await panel.findByText("PhysicalDrive0")).closest("li")!;
    const sshDisk = (await panel.findByText("/dev/nvme1n2")).closest("li")!;
    expect(panel.queryByText(/IsBoot|IsSystem/)).not.toBeInTheDocument();
    expect(panel.queryByText("/ ← /dev/nvme1n2p1")).not.toBeInTheDocument();
    expect(within(localDisk).getByText("시스템 디스크")).toBeVisible();
    expect(within(sshDisk).getByText("시스템 디스크")).toBeVisible();
    const group = panel.getByText("시스템 디스크 포함").closest("li")!;
    expect(within(group).getByText("/dev/nvme1n1").closest("li")).not.toHaveTextContent("시스템 디스크");
    expect(within(group).getByText("/dev/nvme4")).toBeVisible();
    expect(calls.filter((call) => call.path.endsWith("/disks")).map((call) => call.path).sort()).toEqual([localPath, path]);
    await user.click(panel.getByRole("button", { name: "전체 새로고침" }));
    expect(calls.filter((call) => call.search === "?refresh=true&compare=true").map((call) => call.path).sort()).toEqual([localPath, path]);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(calls.some((call) => call.method !== "GET")).toBe(false);
  });

  it("filters changes, preserves the previous rows across reopen and isolates a changed SSH host", async () => {
    const user = userEvent.setup();
    const boot = diskFixture({ path: "PhysicalDrive0", system: true });
    const old = diskFixture({ path: "PhysicalDrive1", model: "Old", serial: "123" });
    const local = inventoryFixture({ platform: "windows", machine: "local", disks: [boot, old] });
    const previous = inventoryFixture({ machine: ssh.id, stacked: [
      { type: "mpath", path: "mpath0", kname_path: "dm-0", aliases: [], parents: ["/dev/sda", "/dev/sdb"], mountpoints: [] },
    ] });
    const next = inventoryFixture({ machine: ssh.id, version: 4, previous_success: previous, disks: [
      previous.disks[0]!, { ...previous.disks[1]!, path: "/dev/nvme4n1" }, diskFixture({ path: "/dev/sdc" }),
    ] });
    let host = { ...ssh, connection_version: "v1" };
    let remote = previous;
    const { calls } = renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [],
      "GET /api/studio/environments": () => [environmentFixture(), host],
      [`GET ${localPath}`]: { ...local, version: 4, previous_success: local, disks: [boot, { ...old, serial: "456" }] },
      [`GET ${path}`]: () => remote,
    }) });
    const open = await screen.findByRole("button", { name: "PC 통합 대시보드" });
    await user.click(open);
    expect(await screen.findByText("최초 조회")).toBeVisible();
    expect(screen.getByText("교체 (추정)").closest("li")).toHaveTextContent("Old · S/N 123 → Old · S/N 456");
    remote = next;
    await user.click(screen.getByRole("button", { name: "lab (qa@lab) 새로고침" }));
    expect(await screen.findByText("신규 1 · 제거 1 · 경로 변경 1")).toBeVisible();
    expect(screen.getByText("경로 변경").closest("li")).toHaveTextContent("/dev/nvme1n1 →/dev/nvme4n1");
    expect(screen.getByText("제거됨").closest("li")).toHaveTextContent("SanDisk Ultra");
    expect(screen.queryByText("시스템 디스크 포함")).toBeNull();
    await user.click(screen.getByRole("checkbox", { name: "변경 내용만 보기" }));
    expect(screen.queryByText("PhysicalDrive0")).toBeNull();
    expect(screen.getByText("신규")).toBeVisible();
    await user.keyboard("{Escape}");
    await user.click(open);
    expect(await screen.findByText("제거됨")).toBeVisible();
    const filter = screen.getByRole("checkbox", { name: "변경 내용만 보기" });
    await user.click(filter);
    host = { ...host, connection_version: "v2" };
    remote = { ...previous, version: 6, disks: [diskFixture({ path: "/dev/new-host" })] };
    act(() => eventsSocket().receive({ type: "environments_changed" }));
    expect(await screen.findByText("최초 조회")).toBeVisible();
    expect(screen.getByRole("checkbox", { name: "변경 내용만 보기" })).toBeChecked();
    await user.click(screen.getByRole("checkbox", { name: "변경 내용만 보기" }));
    expect(screen.getByText("/dev/new-host")).toBeVisible();
    expect(screen.queryByText("제거됨")).toBeNull();
    expect(screen.getByText("교체 1")).toBeVisible();
    expect(calls.filter((call) => call.path.endsWith("/disks")).every((call) => call.search.includes("compare=true"))).toBe(true);
  });

  it("uses the highest version even when a refresh and duplicate events resolve out of order", async () => {
    const user = userEvent.setup();
    const first = inventoryFixture({ machine: ssh.id, disks: [] });
    const second = { ...first, version: 4, previous_success: first, disks: [diskFixture({ path: "/dev/new" })] };
    let finish!: (list: DiskInventory) => void;
    let answer: DiskInventory | Promise<DiskInventory> = first;
    renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [],
      "GET /api/studio/environments": [ssh],
      [`GET ${path}`]: () => answer,
    }) });
    await user.click(await screen.findByRole("button", { name: "PC 통합 대시보드" }));
    await screen.findByText("최초 조회");
    answer = new Promise((resolve) => { finish = resolve; });
    await user.click(screen.getByRole("button", { name: "전체 새로고침" }));
    const event = () => eventsSocket().receive({ type: "disks_changed", machine: ssh.id });
    answer = first;
    await act(async () => { event(); event(); });
    expect(screen.getByText("디스크 조회 중…")).toBeVisible();
    await act(async () => finish(second));
    expect(await screen.findByText("신규 1")).toBeVisible();
    await act(async () => event());
    expect(screen.getByText("/dev/new")).toBeVisible();
    answer = second;
    await act(async () => event());
    expect(screen.getByText("신규 1")).toBeVisible();
    let fail!: () => void;
    answer = new Promise((_, reject) => { fail = () => reject(new Error("offline")); });
    await user.click(screen.getByRole("button", { name: "전체 새로고침" }));
    answer = second;
    await act(async () => event());
    answer = new Promise((resolve) => { finish = resolve; });
    await act(async () => event());
    await act(async () => fail());
    expect(await screen.findByText(/디스크 조회 실패/)).toBeVisible();
    await act(async () => finish(second));
    expect(screen.getByText(/디스크 조회 실패/)).toBeVisible();
    expect(screen.queryByText("제거됨")).toBeNull();
    answer = second;
    await act(async () => event());
    expect(screen.getByText("신규 1")).toBeVisible();
  });

  it("accepts a newer refresh after a cache error and fences off pre-reconnect requests", async () => {
    const user = userEvent.setup();
    const first = inventoryFixture({ machine: ssh.id, disks: [] });
    const next = { ...first, version: 4, previous_success: first, disks: [diskFixture({ path: "/dev/new" })] };
    let finish!: (list: DiskInventory) => void;
    let answer: DiskInventory | Promise<DiskInventory> | Response = first;
    renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [],
      "GET /api/studio/environments": [ssh],
      [`GET ${path}`]: () => answer,
    }) });
    await user.click(await screen.findByRole("button", { name: "PC 통합 대시보드" }));
    await screen.findByText("최초 조회");
    const refresh = screen.getByRole("button", { name: "전체 새로고침" });
    answer = new Promise((resolve) => { finish = resolve; });
    await user.click(refresh);
    answer = jsonResponse({ error: { code: "offline", message: "offline" } }, 503);
    await act(async () => eventsSocket().receive({ type: "disks_changed", machine: ssh.id }));
    await act(async () => finish(next));
    expect(await screen.findByText("신규 1")).toBeVisible();
    answer = new Promise((resolve) => { finish = resolve; });
    await user.click(refresh);
    answer = { ...first, version: 1 };
    await act(async () => eventsSocket().open());
    expect(await screen.findByText("최초 조회")).toBeVisible();
    expect(refresh).not.toHaveAttribute("aria-disabled", "true");
    await act(async () => finish({ ...next, version: 5 }));
    expect(await screen.findByText("최초 조회")).toBeVisible();
    expect(screen.queryByText("/dev/new")).toBeNull();
  });

  it("keeps unavailable and failed hosts distinct from empty disks and allows a separate login", async () => {
    const user = userEvent.setup();
    const last = inventoryFixture({ machine: ssh.id, note: null });
    let inventory = inventoryFixture({ machine: ssh.id, error: "인증 실패", last_good: last, disks: [] });
    const { calls } = renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [],
      "GET /api/studio/environments": [ssh, { ...ssh, id: "ssh:b", detail: "qa@b", available: false }],
      [`GET ${path}`]: () => inventory,
    }) });
    await user.click(await screen.findByRole("button", { name: "PC 통합 대시보드" }));
    expect(await screen.findByText(/인증 실패/)).toBeVisible();
    expect(screen.getByText(/사용할 수 없는 실행 환경/)).toBeVisible();
    expect(screen.queryByText("/dev/sda")).toBeNull();
    await user.click(screen.getByRole("button", { name: "SSH로 로그인해 조회" }));
    expect(screen.getByTestId("xterm-ssh-disk-query:ssh:lab")).toHaveAttribute("data-query-url", expect.stringContaining(path + "/ssh/ws"));
    await user.keyboard("{Escape}");
    inventory = { ...last, version: 4, disks: [last.disks[1]!], warnings: ["루트 장치 누락"] };
    await user.click(screen.getByRole("button", { name: "lab (qa@lab) 새로고침" }));
    expect(await screen.findByText("시스템 디스크를 확인하지 못했습니다.")).toBeVisible();
    expect(screen.getByText("루트 장치 누락")).toBeVisible();
    expect(calls.filter((call) => call.path.endsWith("/disks")).map((call) => call.path)).toEqual([path, path]);
  });
});

describe("test SSD disk list", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    onStateByTerminal.clear();
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
  });

  it("checks the system disk even with the allowlist off and reports missing identification", async () => {
    const shell = terminalFixture({ id: "t1", environment: rig });
    renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [shell],
      [`GET ${DISKS_PATH}`]: inventoryFixture({ disks: [], error: "lsblk 실패" }),
    }) });
    expect(await screen.findByText("디스크 조회 실패")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "허용 디스크" }));
    expect(screen.getByRole("switch", { name: "허용 디스크 사용" })).not.toBeChecked();
    expect(screen.queryByRole("region", { name: "디스크 목록" })).not.toBeInTheDocument();
  });

  /** Renders with a PUT that applies the body, and opens the rig tab and its disk list. */
  async function openList(overrides: Record<string, unknown> = {}, ssh = false) {
    const user = userEvent.setup();
    const puts: unknown[] = [];
    let version = 1;
    const rendered = renderStudio(<TerminalWorkspace />, {
      routes: routes({
        [`GET ${DISKS_PATH}`]: inventoryFixture(),
        "PUT /api/studio/terminals/t2/test-devices": ({ body }: { body: unknown }) => {
          puts.push(body);
          version += 1;
          return { ...testShell, test_devices: (body as { devices: string[] }).devices, test_devices_version: version };
        },
        ...overrides,
      }),
    });
    if (ssh) await user.click(await screen.findByRole("button", { name: /PowerShell.*1개/ }));
    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    const bar = screen.getByRole("region", { name: "허용 디스크 관리" });
    const panel = within(bar).getByRole("region", { name: "디스크 목록" });
    return { user, bar, panel, puts, calls: rendered.calls, openSettings: rendered.shell.openSettings };
  }

  const diskGets = (calls: FetchCall[]) => calls.filter((call) => call.method === "GET" && call.path === DISKS_PATH);

  it.each([true, false])("only queries SSH disks while enabled (shared login %s)", async (shared_login) => {
    const user = userEvent.setup();
    const environment = environmentFixture({ id: "ssh:rig", kind: "ssh", location: "remote", shared_login });
    const shell = terminalFixture({ id: "ssh-tab", environment });
    const path = "/api/studio/environments/ssh%3Arig/disks";
    let version = 0;
    const { calls } = renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/terminals": [shell],
      "GET /api/studio/environments": [environment],
      [`GET ${path}`]: inventoryFixture({ machine: environment.id, environment_id: environment.id }),
      "PUT /api/studio/terminals/ssh-tab/test-devices": () => ({
        ...shell, test_devices_version: ++version, disk_allowlist_enabled: version === 1,
      }),
    }) });
    await user.click(await screen.findByRole("button", { name: "허용 디스크" }));
    const toggle = await screen.findByRole("switch", { name: "허용 디스크 사용" });
    const login = () => act(() => eventsSocket().receive({ type: "disks_changed", machine: environment.id, invalidated: true }));
    const queries = () => calls.filter((call) => call.path === path);
    expect(toggle).not.toBeChecked();
    login();
    expect(queries()).toHaveLength(0);
    await user.click(toggle);
    await waitFor(() => expect(queries()).toHaveLength(1));
    expect(screen.getByRole("switch", { name: "디스크 목록 확인" })).not.toBeChecked();
    await user.click(toggle);
    await waitFor(() => expect(toggle).not.toBeChecked());
    login();
    expect(queries()).toHaveLength(1);
  });

  it("uses the shared SSH login without offering a second password prompt", async () => {
    const environment = environmentFixture({ id: "ssh:rig", kind: "ssh", location: "remote", shared_login: true });
    const { panel } = await openList({
      "GET /api/studio/terminals": [devShell, { ...testShell, environment }],
      "GET /api/studio/environments": [environmentFixture(), environment],
      "GET /api/studio/environments/ssh%3Arig/disks": inventoryFixture({
        machine: environment.id, environment_id: environment.id, disks: [], error: "공유 로그인 대기 중",
      }),
    }, true);
    await within(panel).findByText(/공유 로그인 대기 중/);
    expect(within(panel).queryByRole("button", { name: "SSH로 로그인해 조회" })).toBeNull();
    expect(within(panel).queryByRole("button", { name: "SSH 호스트 설정" })).toBeNull();
  });

  it("opens a new SSH shell instead of querying disks from a tab with outdated connection settings", async () => {
    const environment = environmentFixture({ id: "ssh:rig", kind: "ssh", location: "remote" });
    const user = userEvent.setup();
    const { calls } = renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "GET /api/studio/terminals": [devShell, { ...testShell, environment, host_changed: true }],
        "GET /api/studio/environments": [environmentFixture(), environment],
        "POST /api/studio/terminals": { ...testShell, id: "new-rig", environment },
        "GET /api/studio/environments/ssh%3Arig/disks": inventoryFixture({ machine: environment.id }),
      }),
    });
    await user.click(await screen.findByRole("button", { name: /PowerShell.*1개/ }));
    await user.click(await screen.findByRole("tab", { name: /rig/ }));
    expect(calls.some((call) => call.path.endsWith("ssh%3Arig/disks"))).toBe(false);
    await user.click(screen.getByRole("button", { name: "새 SSH 터미널 열기" }));
    expect(calls.find((call) => call.method === "POST" && call.path === "/api/studio/terminals")?.body)
      .toMatchObject({ environment_id: environment.id });
  });

  it("reloads the disk list when SSH connects while the first request is still pending", async () => {
    const environment = environmentFixture({ id: "ssh:rig", kind: "ssh", location: "remote", shared_login: true });
    const inventory = inventoryFixture({ machine: environment.id, environment_id: environment.id });
    let finishFirst!: (value: DiskInventory) => void;
    const beforeLogin = new Promise<DiskInventory>((resolve) => { finishFirst = resolve; });
    let requests = 0;
    const { panel } = await openList({
      "GET /api/studio/terminals": [devShell, { ...testShell, environment }],
      "GET /api/studio/environments": [environmentFixture(), environment],
      "GET /api/studio/environments/ssh%3Arig/disks": () => ++requests === 1 ? beforeLogin : inventory,
    }, true);
    expect(requests).toBe(1);
    act(() => eventsSocket().receive({ type: "disks_changed", machine: environment.id, invalidated: true }));
    expect(await within(panel).findByText("/dev/sda")).toBeInTheDocument();
    await act(async () => finishFirst({ ...inventory, disks: [], error: "공유 로그인 대기 중" }));
    expect(within(panel).getByText("/dev/sda")).toBeInTheDocument();
  });

  it.each(["normal", "lost", "reconnect"])("reads the private SSH result from cache (%s)", async (scenario) => {
    const environment = environmentFixture({ id: "ssh:rig", kind: "ssh", location: "remote", connection_version: "v2" });
    const shell = { ...testShell, environment };
    const sshDisksPath = "/api/studio/environments/ssh%3Arig/disks";
    let interrupt = scenario === "reconnect";
    let list = inventoryFixture({
      machine: environment.id, environment_id: environment.id, disks: [], note: null, error: "SSH 키 인증 실패",
    });
    const { user, panel, openSettings, calls } = await openList({
      "GET /api/studio/terminals": [devShell, shell],
      "GET /api/studio/environments": [environmentFixture(), environment],
      [`GET ${sshDisksPath}`]: ({ url }: { url: URL }) => {
        if (url.searchParams.has("refresh")) throw new Error("lost connection");
        if (interrupt && url.searchParams.has("cache_only")) {
          interrupt = false;
          return new Promise(() => {});
        }
        return list;
      },
    }, true);
    await within(panel).findByText(/SSH 키 인증 실패/);
    await user.click(within(panel).getByRole("button", { name: "SSH 호스트 설정" }));
    expect(openSettings).toHaveBeenCalledWith({ sshHostId: "rig" });
    if (scenario !== "normal") {
      await user.click(within(panel).getByRole("button", { name: "새로고침" }));
      await within(panel).findByText(/서버에 연결할 수 없습니다/);
    }
    await user.click(within(panel).getByRole("button", { name: "SSH로 로그인해 조회" }));
    const dialog = within(screen.getByRole("dialog", { name: "SSH로 디스크 조회" }));
    const queryId = `ssh-disk-query:${environment.id}`;
    expect(dialog.getByTestId(`xterm-${queryId}`)).toHaveAttribute(
      "data-query-url", expect.stringContaining(`${sshDisksPath}/ssh/ws?connection_version=v2`),
    );
    expect(screen.getAllByRole("tab")).toHaveLength(1);
    expect(screen.getByRole("tab", { name: /rig/ })).toHaveAttribute("aria-selected", "true");

    list = inventoryFixture({ machine: environment.id, environment_id: environment.id, version: 4 });
    const beforeExit = calls.length;
    act(() => onStateByTerminal.get(queryId)?.({ ...shell, status: "exited", exit_code: 0 }));
    expect(dialog.getByRole("status")).toHaveTextContent("디스크 목록을 갱신했습니다");
    if (scenario === "reconnect") await act(async () => eventsSocket().open());
    await user.click(dialog.getByRole("button", { name: "목록으로 돌아가기" }));
    expect(await within(panel).findByText("/dev/sda")).toBeInTheDocument();
    const reads = calls.slice(beforeExit).filter((call) => call.path === sshDisksPath);
    expect(reads.map((call) => call.search)).toEqual(
      scenario === "reconnect" ? ["?cache_only=true", "?cache_only=true"] : ["?cache_only=true"],
    );
    if (scenario === "reconnect") expect(reads[0]?.signal?.aborted).toBe(true);
  });

  it("lists the environment's disks and picks one with the list's version", async () => {
    const { user, bar, panel, puts, calls } = await openList();

    const sdb = await within(panel).findByText("/dev/sdb");
    const sdbMeta = within(sdb.closest("li")!).getByText(/^SanDisk Ultra/);
    expect(sdbMeta).toHaveTextContent("SanDisk Ultra · S/N 4C53 · 64.0 GB · usb · WWN naa.5000c500a1b2c3d4e5f60718293a4b5c");
    expect(sdbMeta).toHaveAttribute("title", "WWN naa.5000c500a1b2c3d4e5f60718293a4b5c");
    const nvme = within(panel).getByText("/dev/nvme1n1").closest("li")!;
    expect(nvme).toHaveTextContent("Samsung SSD 990 PRO · S/N S7KX123 · 2.00 TB · nvme · WWN eui.002538b231b4c3a1");
    expect(nvme).toHaveTextContent("/dev/disk/by-id/nvme-Samsung_SSD_990_PRO_S7KX123 외 1개");
    await user.click(nvme.querySelector("summary")!);
    expect(nvme.querySelector("details")).toHaveAttribute("open");
    expect(nvme.querySelector("details div code")).toHaveTextContent("/dev/disk/by-id/nvme-eui.0025");
    expect(nvme).toHaveTextContent("파티션: /dev/nvme1n1p1 (/mnt/t)");
    expect(nvme).toHaveTextContent("NVMe 컨트롤러 · pcie");
    expect(within(panel).getByText("시스템 디스크").closest("li")).toHaveTextContent("근거: `/` ← /dev/sda");
    expect(panel).toHaveTextContent("WSL VM의 가상 디스크 목록이다");
    expect(panel).toHaveTextContent(/조회: \d{2}:\d{2}:\d{2}/);
    expect(within(panel).getByText("시스템 디스크")).toBeInTheDocument();
    expect(within(bar).getByText("/dev/nvme1n1", { selector: ".ss-test-devices__chip code" })).toHaveAttribute(
      "title",
      "/dev/nvme1n1\nSamsung SSD 990 PRO · S/N S7KX123",
    );
    expect(within(panel).getByRole("button", { name: "/dev/nvme1n1 지정됨" })).toBeDisabled();
    expect(diskGets(calls).map((call) => call.search)).toEqual([""]);

    await user.click(within(panel).getByRole("button", { name: "/dev/sdb 지정" }));
    await waitFor(() => expect(puts).toEqual([{ devices: ["/dev/nvme1n1", "/dev/sdb"], version: 1, disks_version: 3 }]));
    expect(await within(panel).findByRole("button", { name: "/dev/sdb 지정됨" })).toBeDisabled();

    await user.click(within(panel).getByRole("button", { name: "/dev/nvme1 지정" }));
    await waitFor(() => expect(puts).toHaveLength(2));
    expect(puts[1]).toEqual({ devices: ["/dev/nvme1n1", "/dev/sdb", "/dev/nvme1"], version: 2, disks_version: 3 });

    // Removing never needs a list (the server keeps the remaining devices' binding).
    await user.click(within(bar).getByRole("button", { name: "/dev/nvme1n1 지정 해제" }));
    await waitFor(() => expect(puts).toHaveLength(3));
    expect(puts[2]).toEqual({ devices: ["/dev/sdb", "/dev/nvme1"], version: 3 });

    expect(within(bar).getByRole("region", { name: "디스크 목록" })).toBeVisible();
  });

  it("keeps confirmation on the selected namespace when a controller is shared", async () => {
    const ns = inventoryFixture().disks[1]!;
    const disks = [{ ...ns, system: true }, { ...ns, path: "/dev/nvme1n2" }];
    const { user, panel, puts } = await openList({ [`GET ${DISKS_PATH}`]: inventoryFixture({ disks }) });
    const buttons = await within(panel).findAllByRole("button", { name: "/dev/nvme1 지정" });
    await user.click(buttons[0]!);
    expect(buttons[0]).toHaveAccessibleDescription(/^시스템 디스크입니다/);
    expect(buttons[1]).toHaveTextContent(/^지정$/);
    await user.click(buttons[1]!);
    expect(buttons[0]).toHaveTextContent(/^지정$/);
    expect(buttons[1]).toHaveAccessibleDescription(/^시스템 디스크입니다/);
    expect(within(panel).getAllByRole("alert")).toHaveLength(1);
    expect(puts).toEqual([]);
  });

  it("asks for a second click before designating a system disk and marks its chip", async () => {
    const { user, bar, panel, puts } = await openList();

    await user.click(await within(panel).findByRole("button", { name: "/dev/sda 지정" }));
    expect(panel).toHaveTextContent("시스템 디스크입니다. 지정해도 '모두 허용'에서 장치 작업을 묻습니다");
    expect(puts).toEqual([]);

    const confirm = within(panel).getByRole("button", { name: "/dev/sda 그래도 지정" });
    expect(confirm).toHaveAccessibleDescription(/^시스템 디스크입니다/);
    await user.click(confirm);
    await waitFor(() => expect(puts).toEqual([{ devices: ["/dev/nvme1n1", "/dev/sda"], version: 1, disks_version: 3 }]));
    const chip = (await within(bar).findByText("/dev/sda", { selector: ".ss-test-devices__chip code" })).closest("li")!;
    expect(within(chip).getByRole("img", { name: "시스템 디스크" })).toBeInTheDocument();
    expect(within(chip).getByText("/dev/sda").title).toContain("시스템 디스크: `/` ← /dev/sda");
  });

  it("warns under the input when a typed name is a system disk, and still adds it", async () => {
    const { user, bar, puts } = await openList();
    const input = within(bar).getByRole("textbox", { name: "허용 디스크 경로" });
    await screen.findByText("/dev/sdb");

    await user.type(input, "/dev/sdb");
    expect(input).not.toHaveAccessibleDescription();
    await user.clear(input);
    await user.type(input, "/dev/sda");
    expect(input).toHaveAccessibleDescription("시스템 디스크입니다. 지정해도 '모두 허용'에서 장치 작업을 묻습니다");
    await user.click(within(bar).getByRole("button", { name: "추가" }));
    await waitFor(() => expect(puts).toEqual([{ devices: ["/dev/nvme1n1", "/dev/sda"], version: 1 }]));
  });

  it.each([
    [
      "the query failed",
      inventoryFixture({ disks: [], note: null, error: "키 인증 호스트만 디스크 목록을 조회할 수 있다: Permission denied." }),
      "키 인증 호스트만 디스크 목록을 조회할 수 있다: Permission denied",
    ],
    [
      "the request failed",
      jsonResponse({ error: { code: "internal", message: "서버 오류" } }, 500),
      "서버 오류",
    ],
  ])("falls back to direct input without a list version when %s", async (_case, answer, reason) => {
    const { user, bar, panel, puts } = await openList({ [`GET ${DISKS_PATH}`]: () => answer });

    expect(
      await within(panel).findByText(`디스크 목록을 가져오지 못했습니다: ${reason}. 장치 경로를 직접 입력할 수 있습니다.`),
    ).toBeInTheDocument();
    expect(bar).toHaveTextContent("시스템 디스크 여부는 조회 결과로 판단합니다.");
    await user.type(within(bar).getByRole("textbox", { name: "허용 디스크 경로" }), "/dev/sdb");
    await user.click(within(bar).getByRole("button", { name: "추가" }));
    await waitFor(() => expect(puts).toEqual([{ devices: ["/dev/nvme1n1", "/dev/sdb"], version: 1 }]));
  });

  it("keeps a manual scan locked across tab switches even after a cached read", async () => {
    let finish!: (result: DiskInventory) => void;
    const scan = new Promise<DiskInventory>((resolve) => { finish = resolve; });
    const { user, panel, calls, puts } = await openList({
      [`GET ${DISKS_PATH}`]: ({ url }: { url: URL }) =>
        url.searchParams.has("refresh") ? scan : inventoryFixture(),
    });
    await within(panel).findByText("/dev/sdb");
    await user.click(within(panel).getByRole("button", { name: "새로고침" }));
    await user.click(screen.getByRole("tab", { name: /PowerShell/ }));
    await user.click(screen.getByRole("tab", { name: /rig/ }));
    expect(diskGets(calls).map((call) => call.search)).toEqual(["", "?refresh=true", ""]);
    const pick = await screen.findByRole("button", { name: "/dev/sdb 지정" });
    expect(pick).toBeDisabled();
    await act(async () => finish(inventoryFixture({ version: 4 })));
    expect(pick).toBeEnabled();
    await user.click(pick);
    expect(puts).toEqual([{ devices: ["/dev/nvme1n1", "/dev/sdb"], version: 1, disks_version: 4 }]);
  });

  it("shares the scan lock and inventory version between local shells", async () => {
    const user = userEvent.setup();
    const cmd = environmentFixture({ id: "cmd", kind: "cmd", label: "CMD" });
    const local = inventoryFixture({ machine: "local", environment_id: "powershell" });
    let finish!: (result: DiskInventory) => void;
    const scan = new Promise<DiskInventory>((resolve) => { finish = resolve; });
    const { calls } = renderStudio(<TerminalWorkspace />, { routes: routes({
      "GET /api/studio/environments": [environmentFixture(), cmd],
      "GET /api/studio/terminals": [devShell, { ...testShell, environment: cmd, title: "CMD" }],
      "GET /api/studio/environments/powershell/disks": ({ url }: { url: URL }) =>
        url.searchParams.has("refresh") ? scan : local,
      "GET /api/studio/environments/cmd/disks": { ...local, environment_id: "cmd" },
      "PUT /api/studio/terminals/t2/test-devices": testShell,
    }) });
    await screen.findByText("/dev/sdb");
    await user.click(screen.getByRole("button", { name: "새로고침" }));
    await user.click(screen.getByRole("tab", { name: /CMD/ }));
    const pick = await screen.findByRole("button", { name: "/dev/sdb 지정" });
    expect(pick).toBeDisabled();
    await act(async () => finish({ ...local, version: 4 }));
    await user.click(pick);
    expect(calls.find((call) => call.method === "PUT")?.body).toMatchObject({ disks_version: 4 });
  });

  it.each(["pending", "failed"])("rejoins a %s terminal scan and handles events during reconnect", async (state) => {
    let finish!: (result: DiskInventory) => void;
    const stale = new Promise<DiskInventory>((resolve) => { finish = resolve; });
    let answer: DiskInventory | Promise<DiskInventory> = inventoryFixture();
    const { user, panel, calls, puts } = await openList({ [`GET ${DISKS_PATH}`]: () => answer });
    const first = eventsSocket();
    await act(async () => first.open());
    await within(panel).findByText("/dev/sdb");
    let finishEvent!: (result: DiskInventory) => void;
    if (state === "failed") {
      answer = new Promise((resolve) => { finishEvent = resolve; });
      await act(async () => first.receive({ type: "disks_changed", machine: rig.id }));
    }
    let fail!: () => void;
    answer = new Promise((_, reject) => { fail = () => reject(new Error("offline")); });
    await user.click(within(panel).getByRole("button", { name: "새로고침" }));
    const request = diskGets(calls).at(-1)!;
    act(() => first.drop());
    if (state === "failed") {
      await act(async () => fail());
      await act(async () => finishEvent(inventoryFixture({ version: 4 })));
      expect(screen.queryByRole("button", { name: "/dev/sdb 지정" })).toBeNull();
    }
    answer = stale;
    await waitFor(() => expect(FakeWebSocket.last()).not.toBe(first));
    const replacement = FakeWebSocket.last();
    await act(async () => replacement.open());
    expect(request.signal?.aborted).toBe(true);
    expect(diskGets(calls).at(-1)).not.toBe(request);
    expect(diskGets(calls).at(-1)?.search).toBe("?refresh=true");
    answer = inventoryFixture({ version: 2 });
    await act(async () => replacement.receive({ type: "disks_changed", machine: rig.id }));
    expect(screen.getByRole("button", { name: "/dev/sdb 지정" })).toBeDisabled();
    await act(async () => finish(inventoryFixture({ version: 1 })));
    await user.click(await screen.findByRole("button", { name: "/dev/sdb 지정" }));
    expect(puts).toEqual([{ devices: ["/dev/nvme1n1", "/dev/sdb"], version: 1, disks_version: 2 }]);
  });

  it("queries again on refresh and designates with the new version", async () => {
    let release: (() => void) | undefined;
    const { user, panel, puts, calls } = await openList({
      [`GET ${DISKS_PATH}`]: ({ url }: { url: URL }) =>
        url.searchParams.get("refresh") === "true"
          ? new Promise((resolve) => {
              release = () => resolve(inventoryFixture({ version: 4, fetched_at: "2026-12-20T02:00:00Z" }));
            })
          : inventoryFixture(),
    });
    await within(panel).findByText("/dev/sdb");

    const refresh = within(panel).getByRole("button", { name: "새로고침" });
    await user.click(within(panel).getByRole("button", { name: "/dev/sda 지정" }));
    expect(within(panel).getByRole("button", { name: "/dev/sda 그래도 지정" })).toBeVisible();
    await user.click(refresh);
    expect(refresh).toHaveAttribute("aria-busy", "true");
    expect(diskGets(calls).map((call) => call.search)).toEqual(["", "?refresh=true"]);
    act(() => release!());
    await waitFor(() => expect(refresh).not.toHaveAttribute("aria-busy"));
    await user.click(within(panel).getByRole("button", { name: "/dev/sda 지정" }));
    expect(puts).toHaveLength(0);
    expect(within(panel).getByRole("button", { name: "/dev/sda 그래도 지정" })).toBeVisible();

    await user.click(within(panel).getByRole("button", { name: "/dev/sdb 지정" }));
    await waitFor(() => expect(puts).toEqual([{ devices: ["/dev/nvme1n1", "/dev/sdb"], version: 1, disks_version: 4 }]));
  });

  it("says to open a new terminal when its SSH host changed since it was opened", async () => {
    const { user, panel } = await openList({
      "PUT /api/studio/terminals/t2/test-devices": () =>
        jsonResponse({ error: { code: "environment_changed", message: "새 터미널을 열어라" } }, 409),
    });
    await user.click(await within(panel).findByRole("button", { name: "/dev/sdb 지정" }));
    expect(
      await screen.findByText(
        "'rig' 터미널: SSH 호스트 접속 설정이 바뀌었습니다. 새 터미널을 열어 허용 디스크를 지정하세요",
      ),
    ).toBeInTheDocument();
  });

  it("reloads the list and says so when it changed since it was shown", async () => {
    let listed = inventoryFixture();
    const { user, panel, calls } = await openList({
      [`GET ${DISKS_PATH}`]: () => listed,
      "PUT /api/studio/terminals/t2/test-devices": () => {
        listed = inventoryFixture({ version: 4, disks: listed.disks.filter((disk) => disk.path !== "/dev/sdb") });
        return jsonResponse({ error: { code: "disks_changed", message: "바뀌었다" } }, 409);
      },
    });

    await user.click(await within(panel).findByRole("button", { name: "/dev/sdb 지정" }));
    expect(
      await screen.findByText("'rig' 터미널: 그사이 디스크 목록이 바뀌어 반영하지 않았습니다. 새 목록을 확인하고 다시 고르세요"),
    ).toBeInTheDocument();
    await waitFor(() => expect(within(panel).queryByText("/dev/sdb")).not.toBeInTheDocument());
    expect(diskGets(calls).map((call) => call.search)).toEqual(["", ""]);
  });

  it("reloads the list when its machine was queried again, and says why a designation was cleared", async () => {
    const { panel, calls } = await openList();
    await within(panel).findByText("/dev/sdb");
    act(() => eventsSocket().open());
    await waitFor(() => expect(diskGets(calls)).toHaveLength(2));

    act(() => eventsSocket().receive({ type: "disks_changed", machine: "local" }));
    act(() => eventsSocket().receive({ type: "disks_changed", machine: "wsl:Ubuntu" }));
    await waitFor(() => expect(diskGets(calls)).toHaveLength(3));

    act(() => eventsSocket().receive({ type: "test_devices_cleared", terminal_id: "t2", reason: "device_changed" }));
    expect(
      await screen.findByText(
        "'rig' 터미널: 조회한 장치가 바뀌거나 없어져 허용 디스크 지정을 해제했습니다",
      ),
    ).toBeInTheDocument();
  });

  it("says when an SSH host edit cleared a designation", async () => {
    await openList();
    act(() => eventsSocket().receive({ type: "test_devices_cleared", terminal_id: "t2", reason: "host_changed" }));
    expect(
      await screen.findByText(
        "'rig' 터미널: SSH 접속 설정이 바뀌어 허용 디스크 지정을 해제했습니다. 새 터미널을 열어 지정하세요",
      ),
    ).toBeInTheDocument();
  });

  it.each([
    ["gitbash", true],
    ["powershell", false],
  ])("matches Git Bash names of a Windows list only in a Git Bash terminal (%s)", async (environmentId, gitbash) => {
    const user = userEvent.setup();
    const kind = environmentId as EnvironmentKind;
    const local = environmentFixture({ id: environmentId, kind, label: environmentId });
    const windows = inventoryFixture({
      environment_id: environmentId,
      machine: "local",
      platform: "windows",
      note: null,
      disks: [
        diskFixture({
          path: "\\\\.\\PhysicalDrive0",
          number: 0,
          gitbash_path: "/dev/sda",
          system: true,
          system_reasons: ["부팅 디스크(IsBoot, C:)"],
          partitions: [
            {
              path: "disk:0:p3",
              number: 3,
              size: null,
              fstype: "NTFS",
              mountpoints: [],
              drive_letter: "C:",
              aliases: [],
              gitbash_path: "/dev/sda3",
            },
          ],
        }),
      ],
    });
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "GET /api/studio/terminals": [terminalFixture({ id: "t3", title: "local", environment: local, disk_allowlist_enabled: true, require_disk_inventory: false })],
        "GET /api/studio/environments": [local],
        [`GET /api/studio/environments/${environmentId}/disks`]: windows,
      }),
    });
    await user.click(await screen.findByRole("tab", { name: /local/ }));
    const bar = screen.getByRole("region", { name: "허용 디스크 관리" });
    await within(bar).findByText("시스템 디스크", { selector: "span" });
    const input = within(bar).getByRole("textbox", { name: "허용 디스크 경로" });

    await user.type(input, "/dev/sda3");
    if (gitbash) expect(input).toHaveAccessibleDescription(/^시스템 디스크입니다/);
    else expect(input).not.toHaveAccessibleDescription();
    // Windows names match in any Windows terminal, ignoring case.
    await user.clear(input);
    await user.type(input, "c:");
    expect(input).toHaveAccessibleDescription(/^시스템 디스크입니다/);
  });

  it.each([
    ["keeps", inventoryFixture({ version: 2, fetched_at: "2026-12-20T00:30:00Z" })],
    ["has no", null],
  ])("%s system-disk warnings from the last successful list after a failed query", async (_case, lastGood) => {
    const failed = inventoryFixture({ version: 3, disks: [], note: null, error: "lsblk 실패", last_good: lastGood });
    const { user, bar, panel, puts } = await openList({
      "GET /api/studio/terminals": [devShell, { ...testShell, test_devices: ["/dev/sda"] }],
      [`GET ${DISKS_PATH}`]: failed,
    });
    expect(await within(panel).findByText("디스크 목록을 가져오지 못했습니다: lsblk 실패. 장치 경로를 직접 입력할 수 있습니다.")).toBeInTheDocument();
    // Never pickable from the last successful list.
    expect(within(panel).queryByRole("list", { name: "디스크" })).not.toBeInTheDocument();
    const chip = within(bar).getByText("/dev/sda", { selector: ".ss-test-devices__chip code" }).closest("li")!;
    const input = within(bar).getByRole("textbox", { name: "허용 디스크 경로" });
    await user.type(input, "/dev/sdb");
    await user.clear(input);
    await user.type(input, "/dev/sda1");

    if (lastGood) {
      expect(panel).toHaveTextContent(/시스템 디스크 판별은 마지막으로 성공한 목록\(조회: \d{2}:\d{2}:\d{2}\)을 계속 씁니다\./);
      expect(within(chip).getByRole("img", { name: "시스템 디스크" })).toBeInTheDocument();
      expect(input).toHaveAccessibleDescription(/^시스템 디스크입니다/);
      expect(panel).toHaveTextContent("시스템 디스크 판별은 마지막으로 성공한 목록");
    } else {
      expect(panel).not.toHaveTextContent("마지막으로 성공한 목록");
      expect(within(chip).queryByRole("img", { name: "시스템 디스크" })).not.toBeInTheDocument();
      expect(input).not.toHaveAccessibleDescription();
      expect(bar).not.toHaveTextContent("시스템 디스크로 확인된");
    }
    // Adding still goes without a list version: the shown list failed.
    await user.click(within(bar).getByRole("button", { name: "추가" }));
    await waitFor(() => expect(puts).toEqual([{ devices: ["/dev/sda", "/dev/sda1"], version: 1 }]));
  });
});
