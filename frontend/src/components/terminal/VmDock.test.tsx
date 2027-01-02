import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { VmMachine, VmStatus, VmTarget } from "../../api";
import { FakeWebSocket, jsonResponse, renderStudio } from "../../test/harness";
import { VmDock } from "./VmDock";

const targets: VmTarget[] = [
  { id: "ssh:lab", label: "실험실 Linux", platform: "linux", target_version: "original" },
  { id: "wsl:Ubuntu 24.04", label: "Ubuntu 24.04", platform: "linux", target_version: null },
];
const stopped: VmStatus = {
  environment_id: "ssh:lab", state: "stopped", vm_id: null, machine_id: null, image: null, iso: null,
  images: ["guest.raw"], machines: [], isos: [], qemu: true, qemu_version: "QEMU 10.0", qemu_img: true,
  kvm: true, whpx: false, tcg: true, graphics: false, free_bytes: 64 * 2 ** 30, accelerator: "kvm", message: "",
};
const running: VmStatus = { ...stopped, state: "running", vm_id: "vm1", image: "guest.raw" };
const diskMachine: VmMachine = {
  machine_id: "disk-machine", name: "테스트 VM", iso: null, boot: "disk", memory_mb: 4096,
  cpus: 2, disk_gb: 32, guest: "linux", force_tcg: false,
};
const physicalDisk = { id: "a".repeat(64), path: "/dev/sdb", model: "테스트 SSD", serial: "LAB-123", size: 512_000_000_000 };
const blockedDisk = { ...physicalDisk, id: "b".repeat(64), path: "/dev/sda", serial: "SYSTEM-456", blocked_reason: "시스템 디스크" };

afterEach(() => vi.unstubAllGlobals());

it("offers a terminal for the selected SSH host when VM access needs login", async () => {
  const user = userEvent.setup();
  const onOpenSsh = vi.fn();
  renderStudio(<VmDock active onOpenConsole={vi.fn()} onOpenSsh={onOpenSsh} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": { ...stopped, state: "unknown", error_code: "ssh_login_required" },
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  await user.click(await screen.findByRole("button", { name: "SSH 터미널 열기" }));
  expect(onOpenSsh).toHaveBeenCalledWith(targets[0]);
});

it.each([
  {
    target: { id: "ssh:lab", label: "실험실 Linux", platform: "linux", target_version: "original" },
    disk: physicalDisk, guest: "linux", query: "?environment_id=ssh%3Alab&target_version=original",
  },
  {
    target: { id: "powershell", label: "로컬 Windows", platform: "windows", target_version: null },
    disk: { ...physicalDisk, path: "\\\\.\\PhysicalDrive2" }, guest: "windows-server-2025", query: "?environment_id=powershell",
  },
] as const)("confirms a physical disk start on $target.label and shows the attached disk", async ({ target, disk, guest, query }) => {
  const user = userEvent.setup();
  const machine = { ...diskMachine, guest };
  let status: VmStatus = { ...stopped, environment_id: target.id, machines: [machine], graphics: true };
  const onOpenConsole = vi.fn();
  const { calls } = renderStudio(<VmDock active onOpenConsole={onOpenConsole} />, {
    routes: {
      "GET /api/studio/vms/targets": [target],
      "GET /api/studio/vms/status": () => status,
      "GET /api/studio/vms/physical-disks": { disks: [disk, blockedDisk] },
      "POST /api/studio/vms/machines/start": () => (status = {
        ...status, state: "running", vm_id: "with-disk", machine_id: machine.machine_id, physical_disk: disk,
      }),
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), target.id);
  await user.click(await screen.findByRole("button", { name: "테스트 VM 실제 디스크 연결 후 시작" }));
  const dialog = screen.getByRole("dialog", { name: "실제 디스크 연결 후 시작" });
  expect(dialog).toHaveTextContent(`${machine.name} · ${target.label}`);
  expect(dialog).toHaveTextContent(`(${target.id}) · VM ${machine.machine_id}`);
  const select = await within(dialog).findByRole("checkbox", { name: /테스트 SSD · S\/N LAB-123 · 512.0 GB/ });
  expect(within(dialog).getByRole("checkbox", { name: /시스템 디스크/ })).toBeDisabled();
  expect(select.closest("label")).toHaveTextContent(disk.path);
  const confirm = within(dialog).getByRole("button", { name: "연결하고 시작" });
  const checkbox = within(dialog).getByRole("checkbox", { name: "선택한 실제 디스크에 쓰기를 허용합니다" });
  expect(confirm).toBeDisabled();
  expect(checkbox).toBeDisabled();
  await user.click(select);
  expect(dialog).toHaveTextContent("게스트가 부팅 중에도 디스크에 쓸 수 있습니다");
  expect(dialog).toHaveTextContent("원본 디스크에 즉시 반영됩니다");
  expect(confirm).toBeDisabled();
  await user.click(checkbox);
  await user.click(confirm);
  await waitFor(() => expect(dialog).not.toBeInTheDocument());
  expect(calls.find(({ path }) => path.endsWith("/physical-disks"))?.search).toBe(query);
  expect(calls.filter(({ path }) => path.endsWith("/machines/start")).map(({ body }) => body)).toEqual([{
    environment_id: target.id, target_version: target.target_version, machine_id: machine.machine_id,
    physical_disk_ids: [disk.id], confirmed: true,
  }]);
  expect(screen.getByText(/연결된 실제 디스크/)).toHaveTextContent(disk.path);
  expect(onOpenConsole).not.toHaveBeenCalled();
  const consoleGroup = screen.getByRole("group", { name: `${machine.name} 콘솔` });
  const powerGroup = screen.getByRole("group", { name: `${machine.name} 전원` });
  expect(within(powerGroup).getByRole("button", { name: "강제 종료" })).toBeVisible();
  const console = within(consoleGroup).getByRole("button", { name: "시리얼 콘솔 열기" });
  await waitFor(() => expect(console).toBeEnabled());
  await user.click(console);
  expect(onOpenConsole).toHaveBeenCalledWith(target.id, "with-disk", target.target_version);
});

it("requires a new physical disk selection on refresh and allows a regular start after a disk query fails", async () => {
  const user = userEvent.setup();
  let failQuery = false;
  let status: VmStatus = { ...stopped, machines: [diskMachine] };
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": () => status,
      "GET /api/studio/vms/physical-disks": () => failQuery
        ? jsonResponse({ error: { code: "connection_failed", message: "디스크 조회에 실패했습니다" } }, 503)
        : { disks: [physicalDisk] },
      "POST /api/studio/vms/machines/start": () => (status = {
        ...status, state: "running", vm_id: "without-disk", machine_id: diskMachine.machine_id,
      }),
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  await user.click(await screen.findByRole("button", { name: "테스트 VM 실제 디스크 연결 후 시작" }));
  const dialog = screen.getByRole("dialog");
  await user.click(await within(dialog).findByRole("checkbox", { name: /LAB-123/ }));
  await user.click(within(dialog).getByRole("checkbox", { name: /쓰기를 허용/ }));
  const confirm = within(dialog).getByRole("button", { name: "연결하고 시작" });
  expect(confirm).toBeEnabled();
  failQuery = true;
  await user.click(within(dialog).getByRole("button", { name: "디스크 목록 새로고침" }));
  expect(await within(dialog).findByRole("alert")).toHaveTextContent("디스크 조회에 실패했습니다");
  expect(confirm).toBeDisabled();
  failQuery = false;
  await user.click(within(dialog).getByRole("button", { name: "다시 시도" }));
  expect(await within(dialog).findByRole("checkbox", { name: /LAB-123/ })).not.toBeChecked();
  expect(within(dialog).getByRole("checkbox", { name: /쓰기를 허용/ })).not.toBeChecked();
  expect(confirm).toBeDisabled();
  await user.click(within(dialog).getByRole("button", { name: "취소" }));
  await user.click(screen.getByRole("button", { name: "테스트 VM 시작" }));
  expect(calls.filter(({ path }) => path.endsWith("/machines/start")).map(({ body }) => body)).toEqual([{
    environment_id: "ssh:lab", target_version: "original", machine_id: diskMachine.machine_id,
  }]);
});

it("clears physical disk confirmation when the SSH target changes and does not offer the action on WSL", async () => {
  const user = userEvent.setup();
  let version = "original";
  FakeWebSocket.reset();
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": () => targets.map((target) => target.id === "ssh:lab" ? { ...target, target_version: version } : target),
      "GET /api/studio/vms/status": ({ url }: { url: URL }) => ({
        ...stopped, environment_id: url.searchParams.get("environment_id"), machines: [diskMachine],
      }),
      "GET /api/studio/vms/physical-disks": { disks: [physicalDisk] },
    },
  });
  const target = await screen.findByLabelText("VM 실행 대상");
  const events = FakeWebSocket.last();
  act(() => events.open());
  await user.selectOptions(target, "ssh:lab");
  await user.click(await screen.findByRole("button", { name: "테스트 VM 실제 디스크 연결 후 시작" }));
  const dialog = screen.getByRole("dialog");
  await user.click(await within(dialog).findByRole("checkbox", { name: /LAB-123/ }));
  await user.click(within(dialog).getByRole("checkbox", { name: /쓰기를 허용/ }));
  version = "changed";
  act(() => events.receive({ type: "environments_changed" }));
  await waitFor(() => expect(dialog).not.toBeInTheDocument());
  expect(target).toHaveValue("");

  await user.selectOptions(target, "ssh:lab");
  await user.click(await screen.findByRole("button", { name: "테스트 VM 실제 디스크 연결 후 시작" }));
  expect(await screen.findByRole("checkbox", { name: /LAB-123/ })).not.toBeChecked();
  expect(screen.getByRole("button", { name: "연결하고 시작" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "취소" }));

  await user.selectOptions(target, "wsl:Ubuntu 24.04");
  expect(await screen.findByRole("button", { name: "테스트 VM 시작" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "테스트 VM 실제 디스크 연결 후 시작" })).not.toBeInTheDocument();
  expect(calls.filter(({ path }) => path.endsWith("/physical-disks")).map(({ search }) => search)).toEqual([
    "?environment_id=ssh%3Alab&target_version=original", "?environment_id=ssh%3Alab&target_version=changed",
  ]);
  expect(calls.some(({ path }) => path.endsWith("/machines/start"))).toBe(false);
});

it("starts a listed image and confirms an immediate power-off of the verified VM", async () => {
  const user = userEvent.setup();
  let status = stopped;
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": () => status,
      "POST /api/studio/vms/start": () => { status = running; return status; },
      "POST /api/studio/vms/stop": () => { status = stopped; return status; },
    },
  });
  const target = await screen.findByRole("combobox", { name: "VM 실행 대상" });
  await user.selectOptions(target, stopped.environment_id);
  await user.click(screen.getByRole("button", { name: "임시 이미지" }));
  const image = screen.getByRole("combobox", { name: "게스트 이미지" });
  await within(image).findByRole("option", { name: "guest.raw" });
  expect(screen.getByRole("button", { name: "VM 시작" })).toBeDisabled();
  await user.selectOptions(image, "guest.raw");
  await user.click(screen.getByRole("button", { name: "VM 시작" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "VM 전원 끄기" })).toBeEnabled());
  await user.click(screen.getByRole("button", { name: "VM 전원 끄기" }));
  const confirmation = screen.getByRole("dialog", { name: "가상 머신 전원 끄기" });
  expect(confirmation).toHaveTextContent("게스트 디스크의 변경 사항이 사라집니다");
  await user.click(within(confirmation).getByRole("button", { name: "전원 끄기" }));
  await waitFor(() => expect(confirmation).not.toBeInTheDocument());
  expect(calls.filter(({ method, path }) => method === "POST" && path.startsWith("/api/studio/vms/")).map(({ body }) => body))
    .toEqual([{ environment_id: "ssh:lab", image: "guest.raw", target_version: "original" }, { environment_id: "ssh:lab", vm_id: "vm1", target_version: "original" }]);
});

it("requires a fresh selection after an SSH host is edited in place", async () => {
  const user = userEvent.setup();
  let version = "original";
  FakeWebSocket.reset();
  renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": () => [{ ...targets[0], target_version: version }],
      "GET /api/studio/vms/status": stopped,
    },
  });
  const target = await screen.findByLabelText("VM 실행 대상");
  const events = FakeWebSocket.last();
  act(() => events.open());
  await user.selectOptions(target, "ssh:lab");
  await user.click(screen.getByRole("button", { name: "임시 이미지" }));
  const image = await screen.findByLabelText("게스트 이미지");
  await user.selectOptions(image, await screen.findByRole("option", { name: "guest.raw" }));
  expect(screen.getByRole("button", { name: "VM 시작" })).toBeEnabled();
  version = "changed";
  act(() => events.receive({ type: "environments_changed" }));
  await waitFor(() => expect(target).toHaveValue(""));
  expect(screen.queryByRole("button", { name: "VM 시작" })).toBeNull();
  await user.selectOptions(target, "ssh:lab");
  await screen.findByRole("option", { name: "guest.raw" });
  expect(screen.getByLabelText("게스트 이미지")).toHaveValue("");
  expect(screen.getByRole("button", { name: "VM 시작" })).toBeDisabled();
});

it("allows a confirmed stop during a background poll and discards the late result", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    let release!: (status: VmStatus) => void;
    const slow = new Promise<VmStatus>((resolve) => { release = resolve; });
    const getStatus = vi.fn().mockReturnValueOnce(running).mockReturnValueOnce(slow).mockReturnValue(stopped);
    const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
      routes: {
        "GET /api/studio/vms/targets": targets,
        "GET /api/studio/vms/status": getStatus,
        "POST /api/studio/vms/stop": stopped,
      },
    });
    await act(async () => {});
    await act(async () => {
      fireEvent.change(screen.getByLabelText("VM 실행 대상"), { target: { value: "ssh:lab" } });
    });
    fireEvent.click(screen.getByRole("button", { name: "VM 전원 끄기" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(getStatus).toHaveBeenCalledTimes(2);
    await act(async () => {
      fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "전원 끄기" }));
    });
    await act(async () => release(running));
    expect(calls.filter(({ path }) => path === "/api/studio/vms/stop")).toHaveLength(1);
    expect(screen.getByText("정지됨")).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it("ignores stale status from another target and encodes an explicit distro name", async () => {
  const user = userEvent.setup();
  let releaseSlow: (status: VmStatus) => void = () => {};
  const slow = new Promise<VmStatus>((resolve) => { releaseSlow = resolve; });
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": ({ url }: { url: URL }) => {
        const id = url.searchParams.get("environment_id")!;
        return id === "ssh:lab" ? slow : { ...stopped, environment_id: id, images: ["ubuntu.img"] };
      },
    },
  });
  const target = await screen.findByRole("combobox", { name: "VM 실행 대상" });
  await user.selectOptions(target, "ssh:lab");
  await user.click(screen.getByRole("button", { name: "임시 이미지" }));
  await user.selectOptions(target, "wsl:Ubuntu 24.04");
  await screen.findByRole("option", { name: "ubuntu.img" });
  await act(async () => releaseSlow(running));
  expect(screen.queryByRole("option", { name: "guest.raw" })).not.toBeInTheDocument();
  const statusRequests = calls.filter(({ path }) => path.endsWith("/vms/status"));
  expect(statusRequests[0]?.signal?.aborted).toBe(true);
  expect(statusRequests[1]?.search).toBe("?environment_id=wsl%3AUbuntu+24.04");
});

it("blocks actions on an unreachable target and restores them after polling confirms recovery", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    let response: VmStatus | Response = running;
    renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
      routes: {
        "GET /api/studio/vms/targets": targets,
        "GET /api/studio/vms/status": () => response,
      },
    });
    await act(async () => {});
    await act(async () => {
      fireEvent.change(screen.getByRole("combobox", { name: "VM 실행 대상" }), { target: { value: "ssh:lab" } });
    });
    fireEvent.click(screen.getByRole("button", { name: "임시 이미지" }));
    const openConsole = screen.getByRole("button", { name: "시리얼 콘솔 열기" });
    const stop = screen.getByRole("button", { name: "VM 전원 끄기" });
    expect(openConsole).toBeEnabled();

    response = jsonResponse({ error: { code: "connection_failed", message: "SSH 연결이 끊겼습니다" } }, 503);
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(screen.getByText("상태 확인 불가")).toBeVisible();
    expect(screen.getByText("SSH 연결이 끊겼습니다")).toBeVisible();
    expect(stop).not.toBeInTheDocument();
    expect(openConsole).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "VM 시작" })).toBeDisabled();

    response = { ...stopped, state: "unknown", message: "VM 상태를 확인하는 중입니다" };
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(screen.getByText("VM 상태를 확인하는 중입니다")).toBeVisible();
    expect(stop).not.toBeInTheDocument();

    response = { ...running, vm_id: "vm2" };
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(screen.getByText("실행 중")).toBeVisible();
    expect(screen.getByRole("button", { name: "VM 전원 끄기" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "시리얼 콘솔 열기" })).toBeEnabled();
  } finally {
    vi.useRealTimers();
  }
});

it("distinguishes identically named disks and rejects a stale deletion confirmation", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    const first: VmMachine = {
      machine_id: "037cb504-f021-47cc-a936-b62baec0781a", name: "Linux", iso: null,
      boot: "disk", memory_mb: 1024, cpus: 1, disk_gb: 8, guest: "linux", force_tcg: false,
    };
    const second = { ...first, machine_id: "bbaf5182-c24b-4925-a6ee-90e5f59302b1" };
    let machines = [first, second];
    const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
      routes: {
        "GET /api/studio/vms/targets": targets,
        "GET /api/studio/vms/status": () => ({ ...stopped, machines }),
      },
    });
    await act(async () => {});
    await act(async () => {
      fireEvent.change(screen.getByLabelText("VM 실행 대상"), { target: { value: "ssh:lab" } });
    });
    expect(screen.getByText("037cb504")).toBeVisible();
    expect(screen.getByText("bbaf5182")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Linux bbaf5182 삭제" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByText("bbaf5182")).toHaveAttribute("title", second.machine_id);
    machines = [first, { ...second, name: "Renamed" }];
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    await act(async () => { fireEvent.click(dialog.getByRole("button", { name: "VM 삭제" })); });
    expect(dialog.getByRole("alert")).toHaveTextContent("VM 정보가 변경되었습니다");
    expect(calls.some(({ path }) => path.endsWith("/machines/delete"))).toBe(false);
  } finally {
    vi.useRealTimers();
  }
});

it("creates separate persistent VMs and uses different IDs for machine settings and running power operations", async () => {
  const user = userEvent.setup();
  const alpine: VmMachine = {
    machine_id: "alpine-machine", name: "Alpine", iso: "alpine.iso", boot: "iso", memory_mb: 2048, cpus: 2, disk_gb: 24, guest: "linux", force_tcg: false,
  };
  const debian: VmMachine = { ...alpine, machine_id: "debian-machine", name: "Debian", iso: null, boot: "disk" };
  let status = { ...stopped, isos: ["alpine.iso"], machines: [debian] };
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": () => status,
      "POST /api/studio/vms/machines/create": () => (status = { ...status, machines: [debian, alpine] }),
      "POST /api/studio/vms/machines/start": () => (status = {
        ...status, state: "running", vm_id: "execution-id", machine_id: alpine.machine_id, iso: alpine.iso, graphics: true,
      }),
      "POST /api/studio/vms/machines/update": () => (status = { ...status, machines: [{ ...debian, name: "Debian 13" }, alpine] }),
      "POST /api/studio/vms/machines/delete": () => (status = { ...status, machines: [alpine] }),
      "POST /api/studio/vms/power": ({ body }: { body: { action: string } }) => {
        if (body.action === "eject") status = { ...status, iso: null };
        if (body.action === "force") status = { ...status, state: "stopped", vm_id: null, machine_id: null };
        return status;
      },
    },
  });

  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  expect(await screen.findByText("여유 공간 64 GiB")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "VM 만들기" }));
  const create = within(screen.getByRole("dialog", { name: "VM 만들기" }));
  await user.type(create.getByLabelText("VM 이름"), "Alpine");
  await user.selectOptions(create.getByLabelText("설치 ISO"), "alpine.iso");
  await user.click(create.getByRole("button", { name: "만들기" }));
  await user.click(await screen.findByRole("button", { name: "Alpine 시작" }));

  expect(await screen.findByRole("button", { name: "그래픽 콘솔 열기" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Debian 시작" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Alpine 설정" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Alpine 삭제" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Debian 설정" }));
  const edit = within(screen.getByRole("dialog", { name: "VM 설정" }));
  expect(edit.getByLabelText("디스크 용량 (GiB)")).toHaveAttribute("readonly");
  await user.type(edit.getByLabelText("VM 이름"), " 13");
  await user.click(edit.getByRole("button", { name: "저장" }));
  await user.click(await screen.findByRole("button", { name: "Debian 13 삭제" }));
  const remove = within(screen.getByRole("dialog", { name: "가상 머신 삭제" }));
  expect(remove.getByText(/디스크의 데이터를 복구할 수 없습니다/)).toBeVisible();
  await user.click(remove.getByRole("button", { name: "VM 삭제" }));

  await user.click(screen.getByRole("button", { name: "정상 종료" }));
  await user.click(screen.getByRole("button", { name: "ISO 분리" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "ISO 분리" })).toBeNull());
  await user.click(screen.getByRole("button", { name: "리셋" }));
  const reset = within(screen.getByRole("dialog", { name: "가상 머신 리셋" }));
  expect(reset.getByText(/디스크가 손상될 수 있습니다/)).toBeVisible();
  await user.click(reset.getByRole("button", { name: "리셋" }));
  await user.click(screen.getByRole("button", { name: "강제 종료" }));
  await user.click(within(screen.getByRole("dialog", { name: "가상 머신 강제 종료" })).getByRole("button", { name: "강제 종료" }));
  await waitFor(() => expect(screen.getByText("정지됨")).toBeVisible());

  const scope = { environment_id: "ssh:lab", target_version: "original" };
  const execution = { ...scope, vm_id: "execution-id" };
  expect(calls.filter(({ method, path }) => method === "POST" && path.startsWith("/api/studio/vms/")).map(({ path, body }) => [path.replace("/api/studio/vms", ""), body])).toEqual([
    ["/machines/create", { ...scope, name: "Alpine", iso: "alpine.iso", boot: "iso", memory_mb: 2048, cpus: 2, disk_gb: 24, guest: "linux", force_tcg: false }],
    ["/machines/start", { ...scope, machine_id: "alpine-machine" }],
    ["/machines/update", { ...scope, machine_id: "debian-machine", name: "Debian 13", iso: null, boot: "disk", memory_mb: 2048, cpus: 2, force_tcg: false }],
    ["/machines/delete", { ...scope, machine_id: "debian-machine", confirmed: true }],
    ["/power", { ...execution, action: "shutdown" }],
    ["/power", { ...execution, action: "eject" }],
    ["/power", { ...execution, action: "reset", confirmed: true }],
    ["/power", { ...execution, action: "force", confirmed: true }],
  ]);
});

it("configures a persistent Windows Server VM and distinguishes its accelerator from the host default", async () => {
  const user = userEvent.setup();
  const machine: VmMachine = {
    machine_id: "windows-machine", name: "Server", iso: "server.iso", boot: "iso",
    memory_mb: 4096, cpus: 1, disk_gb: 64, guest: "windows-server-2025", force_tcg: false,
  };
  let status: VmStatus = {
    ...stopped, environment_id: "ssh:windows", images: [], isos: ["server.iso"],
    kvm: false, whpx: true, graphics: true, accelerator: "whpx",
  };
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": [
        ...targets,
        { id: "powershell", label: "로컬 PowerShell", platform: "windows", target_version: null },
        { id: "ssh:windows", label: "실험실", platform: "windows", target_version: "windows-version" },
      ],
      "GET /api/studio/vms/status": ({ url }: { url: URL }) => {
        const id = url.searchParams.get("environment_id");
        if (id === "powershell") return { ...status, environment_id: id, whpx: false, accelerator: "tcg" };
        return id === status.environment_id ? status : stopped;
      },
      "POST /api/studio/vms/machines/create": () => (status = { ...status, machines: [machine] }),
      "POST /api/studio/vms/machines/update": () => (status = { ...status, machines: [{ ...machine, force_tcg: true }] }),
      "POST /api/studio/vms/machines/start": () => (status = {
        ...status, state: "running", vm_id: "server-execution", machine_id: machine.machine_id, accelerator: "tcg",
      }),
    },
  });
  const target = await screen.findByLabelText("VM 실행 대상");
  await user.selectOptions(target, "ssh:lab");
  await user.click(screen.getByRole("button", { name: "임시 이미지" }));
  await user.selectOptions(target, "powershell");
  expect(await screen.findByText("TCG", { exact: true })).toBeVisible();
  expect(screen.queryByRole("button", { name: "임시 이미지" })).toBeNull();
  expect(screen.queryByLabelText("게스트 이미지")).toBeNull();
  await user.selectOptions(target, "ssh:windows");
  expect(await screen.findByText("WHPX", { exact: true })).toBeVisible();
  expect(screen.getByText("호스트 기본 가속기")).toHaveTextContent("WHPX");
  await user.click(screen.getByRole("button", { name: "VM 만들기" }));
  const create = within(screen.getByRole("dialog", { name: "VM 만들기" }));
  await user.type(create.getByLabelText("VM 이름"), "Server");
  await user.selectOptions(create.getByLabelText("설치 ISO"), "server.iso");
  await user.selectOptions(create.getByLabelText("게스트 프로필"), "windows-server-2025");
  expect(create.getByLabelText("메모리 (MiB)")).toHaveValue(4096);
  expect(create.getByLabelText("메모리 (MiB)")).toHaveAttribute("min", "4096");
  expect(create.getByLabelText("CPU 수")).toHaveValue(1);
  expect(create.getByLabelText("디스크 용량 (GiB)")).toHaveValue(64);
  expect(create.getByLabelText("디스크 용량 (GiB)")).toHaveAttribute("min", "32");
  expect(create.getByRole("checkbox", { name: "TCG 강제 사용" })).not.toBeChecked();
  expect(create.getByRole("checkbox", { name: "TCG 강제 사용" })).toHaveAccessibleDescription(/WHPX에서 Windows Server 2025 부팅이 멈추거나 불안정하면/);
  await user.click(create.getByRole("button", { name: "만들기" }));
  expect(await screen.findByText(/^Windows Server 2025 · 1 vCPU/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Server 설정" }));
  const edit = within(screen.getByRole("dialog", { name: "VM 설정" }));
  expect(edit.getByLabelText("게스트 프로필")).toHaveValue("Windows Server 2025");
  expect(edit.getByLabelText("게스트 프로필")).toHaveAttribute("readonly");
  await user.click(edit.getByRole("checkbox", { name: "TCG 강제 사용" }));
  await user.click(edit.getByRole("button", { name: "저장" }));
  const scope = { environment_id: "ssh:windows", target_version: "windows-version" };
  expect(calls.find(({ path }) => path.endsWith("/machines/create"))?.body).toEqual({
    ...scope, name: "Server", iso: "server.iso", boot: "iso", memory_mb: 4096, cpus: 1,
    disk_gb: 64, guest: "windows-server-2025", force_tcg: false,
  });
  expect(calls.find(({ path }) => path.endsWith("/machines/update"))?.body).toEqual({
    ...scope, machine_id: "windows-machine", name: "Server", iso: "server.iso",
    boot: "iso", memory_mb: 4096, cpus: 1, force_tcg: true,
  });
  expect(await screen.findByText("TCG 강제 사용")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Server 설정" }));
  expect(within(screen.getByRole("dialog")).getByRole("checkbox", { name: "TCG 강제 사용" })).toBeChecked();
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "취소" }));
  await user.click(screen.getByRole("button", { name: "Server 시작" }));
  expect(await screen.findByText("실행 중 가속기")).toHaveTextContent("TCG");
  expect(screen.getByText("호스트 기본 가속기")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "그래픽 콘솔 열기" }));
  const graphics = within(screen.getByRole("dialog", { name: "그래픽 콘솔 · Server" }));
  expect(graphics.getByRole("button", { name: "Ctrl+Alt+Del 보내기" })).toBeDisabled();
});

it("blocks Windows Server guest creation and start without graphics while preserving Linux creation", async () => {
  const user = userEvent.setup();
  renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": {
        ...stopped, isos: ["server.iso"], free_bytes: 31 * 2 ** 30,
        machines: [{
          machine_id: "server", name: "Server", iso: "server.iso", boot: "iso",
          memory_mb: 4096, cpus: 2, disk_gb: 64, guest: "windows-server-2025", force_tcg: false,
        }],
      },
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  expect(await screen.findByRole("button", { name: "Server 시작" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "VM 만들기" }));
  const dialog = within(screen.getByRole("dialog", { name: "VM 만들기" }));
  const guest = dialog.getByLabelText("게스트 프로필");
  const submit = dialog.getByRole("button", { name: "만들기" });
  await user.selectOptions(guest, "windows-server-2025");
  expect(dialog.getByLabelText("CPU 수")).toHaveValue(2);
  expect(dialog.getByText("이 실행 대상에서 그래픽 콘솔을 사용할 수 없습니다.")).toBeVisible();
  expect(dialog.getByText(/32 GiB 이상의 여유 공간이 필요합니다/)).toBeVisible();
  expect(submit).toBeDisabled();
  await user.selectOptions(guest, "linux");
  expect(submit).toBeEnabled();
});

it("streams an ISO as a binary body, shows progress, allows cancel and retry, and confirms deletion", async () => {
  const user = userEvent.setup();
  let upload: MockUpload | undefined;
  class MockUpload {
    upload: { onprogress?: (event: { loaded: number }) => void; onload?: () => void } = {};
    onload?: () => void;
    onabort?: () => void;
    status = 0;
    responseText = "";
    open = vi.fn();
    setRequestHeader = vi.fn();
    send = vi.fn();
    abort = vi.fn(() => this.onabort?.());

    constructor() { upload = this; }

    respond(status: number, body: unknown) {
      this.status = status;
      this.responseText = JSON.stringify(body);
      this.onload?.();
    }
  }
  vi.stubGlobal("XMLHttpRequest", MockUpload);
  let status = { ...stopped, environment_id: "wsl:Ubuntu 24.04" };
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": () => status,
      "POST /api/studio/vms/isos/delete": () => (status = { ...status, isos: [] }),
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), status.environment_id);
  const isoButton = screen.getByRole("button", { name: "ISO 관리" });
  await waitFor(() => expect(isoButton).toBeEnabled());
  await user.click(isoButton);
  const dialog = within(screen.getByRole("dialog", { name: "ISO 관리" }));
  const file = new File([new Uint8Array(1024)], "guest & tools.iso");
  await user.upload(dialog.getByLabelText("설치 ISO 파일"), file);
  const uploadButton = dialog.getByRole("button", { name: "ISO 업로드" });
  await user.click(uploadButton);
  expect(upload?.open).toHaveBeenCalledWith("POST", "/api/studio/vms/isos/upload?environment_id=wsl%3AUbuntu+24.04&name=guest+%26+tools.iso&size=1024");
  expect(upload?.setRequestHeader).toHaveBeenCalledWith("Content-Type", "application/octet-stream");
  expect(upload?.send).toHaveBeenCalledWith(file);
  act(() => upload?.upload.onprogress?.({ loaded: 512 }));
  expect(dialog.getByRole("progressbar", { name: "전송 중 50%" })).toHaveValue(512);
  await user.click(dialog.getByRole("button", { name: "업로드 취소" }));
  expect(upload?.abort).toHaveBeenCalledOnce();
  expect(dialog.getByText("ISO 업로드를 취소했습니다.")).toBeVisible();

  await waitFor(() => expect(uploadButton).toBeEnabled());
  await user.click(uploadButton);
  await act(async () => upload?.respond(409, { error: { code: "already_exists", message: "이미 등록된 ISO입니다." } }));
  expect(dialog.getByText("이미 등록된 ISO입니다.")).toBeVisible();

  await waitFor(() => expect(uploadButton).toBeEnabled());
  await user.click(uploadButton);
  act(() => upload?.upload.onload?.());
  expect(dialog.getByRole("progressbar", { name: "전송 완료 · 대상에서 검증 중…" })).toHaveValue(1024);
  status = { ...status, isos: [file.name] };
  await act(async () => upload?.respond(200, { name: file.name, sha256: "verified-digest" }));
  expect(dialog.getByText(`${file.name} 업로드 완료`)).toBeVisible();
  expect(dialog.getByText("verified-digest")).toBeVisible();
  await user.click(await dialog.findByRole("button", { name: `${file.name} 삭제` }));
  const remove = within(screen.getByRole("dialog", { name: "ISO 삭제" }));
  await user.click(remove.getByRole("button", { name: "ISO 삭제" }));
  expect(await screen.findByText("저장된 설치 ISO가 없습니다.")).toBeVisible();
  expect(calls.find(({ path }) => path.endsWith("/isos/delete"))?.body).toEqual({
    environment_id: status.environment_id, target_version: null, name: file.name, confirmed: true,
  });
});


it("keeps unsaved settings when a newly unverified instance blocks the update", async () => {
  const user = userEvent.setup();
  const initial = { ...stopped, machines: [diskMachine] };
  const partial = {
    ...initial, state: "unknown", message: "실행 기록을 확인하세요.",
    instances: [{ state: "unknown", vm_id: null, message: "QMP 연결 실패" }],
  };
  renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": vi.fn().mockReturnValueOnce(initial).mockReturnValue(partial),
      "POST /api/studio/vms/machines/update": partial,
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  await user.click(await screen.findByRole("button", { name: "테스트 VM 설정" }));
  const dialog = within(screen.getByRole("dialog"));
  await user.type(dialog.getByLabelText("VM 이름"), " 2");
  await user.click(dialog.getByRole("button", { name: "저장" }));
  expect(await dialog.findByRole("alert")).toHaveTextContent("실행 기록을 확인하세요.");
  expect(dialog.getByLabelText("VM 이름")).toHaveValue("테스트 VM 2");
  expect(dialog.getByRole("button", { name: "저장" })).toBeDisabled();
});

it("keeps verified actions available during partial recovery and confirms the selected execution", async () => {
  const user = userEvent.setup();
  const active = {
    machine_id: diskMachine.machine_id, vm_id: "verified", state: "running" as const, image: null,
    accelerator: "kvm" as const, serial: true, graphics: false, iso: null, message: "",
  };
  const idle = { ...diskMachine, machine_id: "not-verified", name: "Other" };
  const status = {
    ...stopped, state: "unknown", machines: [diskMachine, idle],
    instances: [active, { state: "unknown", vm_id: null, message: "QMP 연결 실패" }],
  };
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": () => status,
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  expect(await screen.findByText("QMP 연결 실패")).toBeVisible();
  expect(screen.getByRole("button", { name: "Other 시작" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Other 삭제" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "리셋" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText(/디스크가 손상될 수 있습니다/)).toHaveTextContent("verified");
  expect(calls.every(({ method }) => method !== "POST")).toBe(true);
  await user.click(dialog.getByRole("button", { name: "취소" }));
});

it.each(["windows-10", "windows-11"] as const)("confirms a single NVMe assignment and blocks new starts during recovery (%s)", async (guest) => {
  const user = userEvent.setup();
  const win11 = guest === "windows-11";
  const machine = { ...diskMachine, guest, disk_gb: 64, nvme_evidence: win11 ? "a".repeat(64) : undefined };
  const controller = {
    id: "c".repeat(64), bdf: "0000:04:00.0", model: "Lab", serial: "TEST001", vendor: "0x1234",
    device: "0xabcd", driver: "nvme", group: "7", namespaces: [{ name: "nvme1n1", size: 1024 }],
  };
  let status: VmStatus = { ...stopped, machines: [machine], graphics: true, windows11: { blocked_reason: null } };
  const run = {
    machine_id: machine.machine_id, vm_id: "new-run", state: "running" as const, nvme_controller: controller,
    image: null, iso: null, accelerator: "kvm" as const, graphics: true, serial: true, message: "",
  };
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": () => status,
      "GET /api/studio/vms/nvme-controllers": { controllers: [
        controller, { ...controller, id: "d".repeat(64), blocked_reason: "혼합 그룹" },
      ] },
      "POST /api/studio/vms/machines/start": () => (status = { ...status, state: "running", instances: [run] }),
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  await user.click(await screen.findByRole("button", { name: /NVMe PCIe 직접 연결 후 시작/ }));
  const dialog = within(screen.getByRole("dialog"));
  expect(await dialog.findByRole("checkbox", { name: /혼합 그룹/ })).toBeDisabled();
  const confirm = dialog.getByRole("button", { name: "연결하고 시작" });
  await user.click(dialog.getAllByRole("checkbox")[0]!);
  expect(confirm).toBeDisabled();
  await user.click(dialog.getByRole("checkbox", { name: /컨트롤러 전체/ }));
  if (win11) {
    expect(confirm).toBeDisabled();
    await user.click(dialog.getByRole("checkbox", { name: /Secure Boot/ }));
    expect(dialog.getByText(/BitLocker/)).toBeVisible();
  }
  await user.click(confirm);
  expect(await screen.findByText("NVMe PCIe 직접 연결")).toBeVisible();
  expect(calls.find(({ path }) => path.endsWith("/machines/start"))?.body).toEqual({
    environment_id: "ssh:lab", target_version: "original", machine_id: machine.machine_id,
    nvme_controller_ids: [controller.id], confirmed: true, ...(win11 ? { win11_acceptance: machine.nvme_evidence } : {}),
  });
  status = { ...status, state: "unknown", instances: [
    { ...run, state: "unknown", nvme_recovery: "failed", message: "확인 필요" },
  ] };
  const refresh = screen.getByRole("button", { name: "상태 새로고침" });
  await waitFor(() => expect(refresh).toBeEnabled());
  await user.click(refresh);
  expect(await screen.findByText("NVMe 복구 실패")).toBeVisible();
  expect(screen.getByRole("button", { name: "테스트 VM 시작" })).toBeDisabled();
});

it.each([null, "승인된 Microsoft 키 등록 VARS를 설치하세요."])("checks Windows 11 requirements and host approval (%s)", async (reason) => {
  const user = userEvent.setup();
  const machine = { ...diskMachine, guest: "windows-11", disk_gb: 64 };
  const status = { ...stopped, graphics: true, isos: ["mock.iso"], machines: [machine],
    windows11: { blocked_reason: reason, cpu: "Lab CPU", release: "Lab release" } };
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": status,
      "POST /api/studio/vms/machines/create": status,
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  const start = await screen.findByRole("button", { name: "테스트 VM 시작" });
  expect(screen.queryByRole("button", { name: /실제 디스크/ })).toBeNull();
  expect(screen.getByRole("button", { name: /NVMe PCIe/ })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "VM 만들기" }));
  const dialog = within(screen.getByRole("dialog"));
  await user.selectOptions(dialog.getByLabelText("게스트 프로필"), "windows-11");
  expect(dialog.queryByLabelText("TCG 강제 사용")).toBeNull();
  expect(dialog.getByLabelText("CPU 수")).toHaveAttribute("min", "2");
  expect(dialog.getByLabelText("메모리 (MiB)")).toHaveAttribute("min", "4096");
  expect(dialog.getByLabelText("디스크 용량 (GiB)")).toHaveAttribute("min", "64");
  const submit = dialog.getByRole("button", { name: "만들기" });
  if (reason) {
    expect(dialog.getByRole("alert")).toHaveTextContent(reason);
    expect(start).toBeDisabled();
    expect(submit).toBeDisabled();
    return;
  }
  expect(dialog.getByText(/Lab CPU/)).toBeVisible();
  await user.type(dialog.getByLabelText("VM 이름"), "Lab");
  await user.selectOptions(dialog.getByLabelText("설치 ISO"), "mock.iso");
  await user.click(submit);
  await waitFor(() => expect(calls.find(({ path }) => path.endsWith("/machines/create"))?.body).toMatchObject({
    guest: "windows-11", memory_mb: 4096, cpus: 2, disk_gb: 64, force_tcg: false, boot: "iso",
  }));
});

it("shows a controller without a block disk and enables selection after a namespace appears", async () => {
  const user = userEvent.setup();
  const path = "/dev/nvme4";
  let ready = false;
  renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": { ...stopped, machines: [diskMachine] },
      "GET /api/studio/vms/physical-disks": () => ready
        ? { disks: [{ ...physicalDisk, path: path + "n1", controllers: [{ path, id: "c".repeat(64) }] }] }
        : { disks: [], unmapped_controllers: [{ path, model: "Lab SSD", serial: "SN4", blocked_reason: "공개된 네임스페이스가 없습니다." }] },
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  await user.click(await screen.findByRole("button", { name: /실제 디스크 연결 후 시작/ }));
  const dialog = within(screen.getByRole("dialog"));
  expect(await dialog.findByRole("checkbox", { name: /nvme4.*Lab SSD.*SN4.*네임스페이스가 없습니다/ })).toBeDisabled();
  expect(dialog.queryByText("연결할 수 있는 실제 디스크가 없습니다.")).toBeNull();
  expect(dialog.getByRole("button", { name: "연결하고 시작" })).toBeDisabled();
  ready = true;
  await user.click(dialog.getByRole("button", { name: "디스크 목록 새로고침" }));
  expect(await dialog.findByRole("checkbox", { name: /nvme4.*네임스페이스 1개/ })).toBeEnabled();
  expect(dialog.queryByText(/SN4/)).toBeNull();
});

it.each([false, true])("includes every namespace from one controller and deduplicates shared disks (also select peer: %s)", async (selectPeer) => {
  const user = userEvent.setup();
  const controllers = ["c", "d"].map((id, index) => ({ id: id.repeat(64), path: "/dev/nvme" + index }));
  const disks = [
    { ...physicalDisk, path: "/dev/nvme0n1", controllers, alternate_paths: [{ id: "9".repeat(64), path: "/dev/nvme1n1" }] },
    { ...physicalDisk, id: "e".repeat(64), path: "/dev/nvme1n2", controllers: controllers.slice(1) },
    { ...blockedDisk, controllers: [{ id: "f".repeat(64), path: "/dev/nvme2" }] },
  ];
  let status: VmStatus = { ...stopped, machines: [diskMachine] };
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": () => status,
      "GET /api/studio/vms/physical-disks": { disks },
      "POST /api/studio/vms/machines/start": () => (status = {
        ...status, state: "running", vm_id: "vm1", physical_disks: disks.slice(0, 2), machine_id: diskMachine.machine_id,
      }),
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  await user.click(await screen.findByRole("button", { name: /실제 디스크 연결 후 시작/ }));
  const dialog = within(screen.getByRole("dialog"));
  expect(await dialog.findByRole("checkbox", { name: /nvme2/ })).toBeDisabled();
  expect(dialog.getAllByText(/함께 잠글 경로 \/dev\/nvme1n1/)).toHaveLength(2);
  await user.click(dialog.getByRole("checkbox", { name: /^\/dev\/nvme1 / }));
  expect(dialog.getByRole("checkbox", { name: /^\/dev\/nvme1 .*네임스페이스 2개/ })).toBeChecked();
  expect(dialog.getByText(/1개 선택 · 연결할 블록 디스크 2개/)).toBeVisible();
  const consent = dialog.getByRole("checkbox", { name: /쓰기를 허용/ });
  if (selectPeer) {
    await user.click(consent);
    await user.click(dialog.getByRole("checkbox", { name: /^\/dev\/nvme0 / }));
    expect(consent).not.toBeChecked();
    expect(dialog.getByText(/2개 선택 · 연결할 블록 디스크 2개/)).toBeVisible();
  }
  await user.click(consent);
  await user.click(dialog.getByRole("button", { name: "연결하고 시작" }));
  expect(calls.find(({ path }) => path.endsWith("/machines/start"))?.body).toMatchObject({
    physical_disk_ids: selectPeer ? [controllers[1]!.id, controllers[0]!.id] : [controllers[1]!.id],
    confirmed: true,
  });
  const attached = await screen.findAllByText(/연결된 실제 디스크/);
  expect(attached).toHaveLength(2);
  expect(attached[0]).toHaveTextContent("함께 잠근 경로 /dev/nvme1n1");
});

it("requires all controllers of a shared subsystem and posts controller IDs only", async () => {
  const user = userEvent.setup();
  const machine = { ...diskMachine, guest: "windows-10" as const };
  const controllers = ["c", "d"].map((token, i) => ({
    id: token.repeat(64), controller: "/dev/nvme" + i, cntlid: i + 1, subsysnqn: "nqn.lab",
    bdf: "0000:0" + (i + 3) + ":00.0", vendor: "1234", device: "5678", serial: "SAME", model: "Lab",
    driver: "nvme", group: String(i + 1),
    namespaces: Array.from({ length: 64 }, (_, j) => ({ name: "nvme" + i + "n" + (j + 1), nsid: j + 1, size: 4096 })),
  }));
  const { calls } = renderStudio(<VmDock active onOpenConsole={vi.fn()} />, {
    routes: {
      "GET /api/studio/vms/targets": targets,
      "GET /api/studio/vms/status": { ...stopped, machines: [machine], graphics: true },
      "GET /api/studio/vms/nvme-controllers": { controllers, multi: true },
      "POST /api/studio/vms/machines/start": { ...running, machines: [machine], machine_id: machine.machine_id, image: null },
    },
  });
  await user.selectOptions(await screen.findByLabelText("VM 실행 대상"), "ssh:lab");
  await user.click(await screen.findByRole("button", { name: /NVMe PCIe 직접 연결 후 시작/ }));
  const dialog = within(screen.getByRole("dialog"));
  const boxes = await dialog.findAllByRole("checkbox");
  expect(boxes).toHaveLength(3);
  expect(dialog.getByText(/nvme1n64 · NSID 64/)).toBeInTheDocument();
  await user.click(boxes[0]!);
  expect(boxes[2]).toBeDisabled();
  expect(dialog.getByRole("status")).toHaveTextContent("/dev/nvme1");
  await user.click(boxes[1]!);
  await user.click(boxes[2]!);
  await user.click(dialog.getByRole("button", { name: "연결하고 시작" }));
  expect(calls.find(({ path }) => path.endsWith("/machines/start"))?.body).toMatchObject({
    nvme_controller_ids: controllers.map((c) => c.id), confirmed: true,
  });
});
