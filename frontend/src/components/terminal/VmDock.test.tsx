import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { VmStatus } from "../../api";
import { FakeWebSocket, jsonResponse, renderStudio } from "../../test/harness";
import { VmDock } from "./VmDock";

const targets = [
  { id: "ssh:lab", label: "실험실 Linux", target_version: "original" },
  { id: "wsl:Ubuntu 24.04", label: "Ubuntu 24.04", target_version: null },
];
const stopped: VmStatus = {
  environment_id: "ssh:lab", state: "stopped", vm_id: null, image: null,
  images: ["guest.raw"], qemu: true, accelerator: "kvm", message: "",
};
const running: VmStatus = { ...stopped, state: "running", vm_id: "vm1", image: "guest.raw" };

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
    .toEqual([{ environment_id: "ssh:lab", image: "guest.raw", target_version: "original" }, { environment_id: "ssh:lab", vm_id: "vm1" }]);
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
    const openConsole = screen.getByRole("button", { name: "시리얼 콘솔 열기" });
    const stop = screen.getByRole("button", { name: "VM 전원 끄기" });
    expect(openConsole).toBeEnabled();

    response = jsonResponse({ error: { code: "connection_failed", message: "SSH 연결이 끊겼습니다" } }, 503);
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(screen.getByText("상태 확인 불가")).toBeVisible();
    expect(screen.getByText("SSH 연결이 끊겼습니다")).toBeVisible();
    expect(stop).toBeDisabled();
    expect(openConsole).toBeDisabled();
    expect(screen.getByRole("button", { name: "VM 시작" })).toBeDisabled();

    response = { ...stopped, state: "unknown", message: "VM 상태를 확인하는 중입니다" };
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(screen.getByText("VM 상태를 확인하는 중입니다")).toBeVisible();
    expect(stop).toBeDisabled();

    response = { ...running, vm_id: "vm2" };
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(screen.getByText("실행 중")).toBeVisible();
    expect(stop).toBeEnabled();
    expect(openConsole).toBeEnabled();
  } finally {
    vi.useRealTimers();
  }
});
