import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { renderStudio } from "../../test/harness";
import { VmGraphicsDialog } from "./VmGraphicsDialog";

const clients = vi.hoisted(() => {
  class MockRfb extends EventTarget {
    static instances: MockRfb[] = [];
    scaleViewport = false;
    focus = vi.fn();
    sendCtrlAltDel = vi.fn();
    disconnect = vi.fn(() => this.socket.close());

    constructor(readonly element: HTMLElement, readonly socket: WebSocket) {
      super();
      MockRfb.instances.push(this);
    }
  }
  return MockRfb;
});

vi.mock("@novnc/novnc", () => ({ default: clients }));

class MockSocket extends EventTarget {
  static CLOSING = 2;
  readyState = 1;
  close = vi.fn(() => { this.readyState = 3; });

  constructor(readonly url: string, readonly protocol: string) { super(); }
}

afterEach(() => {
  clients.instances = [];
  vi.unstubAllGlobals();
});

it("opens and reconnects a same-origin binary console, focuses the guest and fits its display", async () => {
  vi.stubGlobal("WebSocket", MockSocket);
  const user = userEvent.setup();
  const { unmount } = renderStudio(
    <VmGraphicsDialog target={{ id: "wsl:Ubuntu 24.04", label: "Ubuntu", platform: "linux", target_version: null }} vmId="execution-1" name="Alpine" guest="linux" available onClose={vi.fn()} />,
    { routes: {} },
  );
  await waitFor(() => expect(clients.instances).toHaveLength(1));
  const first = clients.instances[0]!;
  const url = new URL(first.socket.url);
  expect(url.host).toBe(window.location.host);
  expect(url.protocol).toBe("ws:");
  expect(url.pathname).toBe("/api/studio/vms/graphics");
  expect(url.searchParams.toString()).toBe("environment_id=wsl%3AUbuntu+24.04&vm_id=execution-1");
  expect(first.socket.protocol).toBe("binary");
  expect(first.scaleViewport).toBe(true);
  act(() => first.dispatchEvent(new Event("connect")));
  expect(screen.getByText("연결됨")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Ctrl+Alt+Del 보내기" })).toBeNull();
  expect(first.focus).toHaveBeenCalledOnce();
  await user.click(screen.getByRole("checkbox", { name: "화면에 맞춤" }));
  expect(first.scaleViewport).toBe(false);
  await user.click(screen.getByRole("button", { name: "크게 보기" }));
  expect(screen.getByRole("dialog")).toHaveClass("ss-vm-graphics--expanded");
  act(() => first.dispatchEvent(new Event("disconnect")));
  expect(screen.getByText("연결 끊김")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "다시 연결" }));
  await waitFor(() => expect(clients.instances).toHaveLength(2));
  expect(first.disconnect).toHaveBeenCalledOnce();
  expect(clients.instances[1]?.scaleViewport).toBe(false);
  unmount();
  expect(clients.instances[1]?.disconnect).toHaveBeenCalledOnce();
});

it("reports the authenticated socket's session expiry to Studio", async () => {
  vi.stubGlobal("WebSocket", MockSocket);
  const { session } = renderStudio(
    <VmGraphicsDialog target={{ id: "ssh:lab", label: "Linux", platform: "linux", target_version: "host version" }} vmId="execution-1" name="Alpine" guest="linux" available onClose={vi.fn()} />,
    { routes: {} },
  );
  await waitFor(() => expect(clients.instances).toHaveLength(1));
  const socket = clients.instances[0]!.socket;
  expect(new URL(socket.url).searchParams.get("target_version")).toBe("host version");
  act(() => socket.dispatchEvent(new CloseEvent("close", { code: 4401 })));
  expect(session.reason()).toBe("expired");
});

it("sends Ctrl+Alt+Del only after connecting a Windows Server guest and refocuses its console", async () => {
  vi.stubGlobal("WebSocket", MockSocket);
  const user = userEvent.setup();
  renderStudio(
    <VmGraphicsDialog
      target={{ id: "powershell", label: "Windows", platform: "windows", target_version: null }}
      vmId="execution-1"
      name="Server"
      guest="windows-server-2025"
      available
      onClose={vi.fn()}
    />,
    { routes: {} },
  );
  const send = screen.getByRole("button", { name: "Ctrl+Alt+Del 보내기" });
  expect(send).toBeDisabled();
  await waitFor(() => expect(clients.instances).toHaveLength(1));
  const client = clients.instances[0]!;
  await user.click(send);
  expect(client.sendCtrlAltDel).not.toHaveBeenCalled();

  act(() => client.dispatchEvent(new Event("connect")));
  expect(send).toBeEnabled();
  client.focus.mockClear();
  await user.click(send);
  expect(client.sendCtrlAltDel).toHaveBeenCalledOnce();
  expect(client.focus).toHaveBeenCalledExactlyOnceWith({ preventScroll: true });

  act(() => client.dispatchEvent(new Event("disconnect")));
  expect(send).toBeDisabled();
});
