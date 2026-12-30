import { act, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Artifact, Terminal } from "../../api";
import {
  environmentFixture,
  FakeWebSocket,
  jsonResponse,
  projectFixture,
  renderStudio,
  terminalFixture,
  workspaceFixture,
} from "../../test/harness";
import { ArtifactsSettings } from "../settings/ArtifactsSettings";
import { TerminalWorkspace } from "./TerminalWorkspace";

vi.mock("./TerminalView", () => ({
  TerminalView: ({ terminal }: { terminal: Terminal }) => <div data-testid={`xterm-${terminal.id}`} />,
}));

const wsl = environmentFixture({ id: "wsl:Ubuntu", kind: "wsl", location: "wsl", label: "Ubuntu" });
const cmd = environmentFixture({ id: "cmd", kind: "cmd", label: "CMD", available: false, detail: "cmd.exe를 찾을 수 없음" });
const worktree = workspaceFixture({ id: "w2", path: "D:\\work\\firmware-x", kind: "worktree", branch: "x", is_main: false });

function artifact(overrides: Partial<Artifact>): Artifact {
  return {
    id: "a1",
    project_id: "p1",
    name: "smart-log",
    kind: "program",
    path: "./out/smart-log",
    command: null,
    environment_id: "wsl:Ubuntu",
    args: ["-H"],
    cwd: null,
    description: null,
    ...overrides,
  };
}

const smart = artifact({});
const build = artifact({
  id: "a2",
  name: "build",
  kind: "command",
  path: null,
  command: "cd build\nmake -j8",
  args: [],
  environment_id: "powershell",
});
const legacy = artifact({ id: "a3", name: "legacy", environment_id: "cmd" });
const gone = artifact({ id: "a4", name: "gone", environment_id: "ssh:deleted" });

function routes(overrides: Record<string, unknown> = {}) {
  return {
    "GET /api/studio/projects": [projectFixture()],
    "GET /api/studio/projects/p1/workspaces": [workspaceFixture(), worktree],
    "GET /api/studio/terminals": [terminalFixture({ id: "t1", workspace_id: "w2", environment: wsl, title: "Ubuntu" })],
    "GET /api/studio/environments": [environmentFixture(), cmd, wsl],
    "GET /api/studio/projects/p1/artifacts": [smart, build, legacy, gone],
    ...overrides,
  };
}

async function openMenu(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "새 터미널" }));
  return screen.getByRole("menu", { name: "새 터미널" });
}

function MenuWithSettings() {
  const [open, setOpen] = useState(false);
  return <><TerminalWorkspace /><button onClick={() => setOpen(true)}>Show settings</button>
    {open && <ArtifactsSettings />}</>;
}

describe("NewTerminalMenu artifacts", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w2" }));
  });

  it("lists the active project's artifacts between the environments and management", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, { routes: routes() });
    await screen.findByRole("tab", { name: /Ubuntu/ });
    const menu = await openMenu(user);

    const section = await within(menu).findByRole("group", { name: "실행 파일 · firmware" });
    const groups = within(menu).getAllByRole("group").map((group) => group.getAttribute("aria-label"));
    expect(groups).toEqual(["로컬", "WSL", "원격 SSH", "실행 파일 · firmware", null]);

    await waitFor(() => expect(within(section).getByRole("menuitem", { name: /smart-log/ })).toBeInTheDocument());
    const items = within(section).getAllByRole("menuitem");
    expect(items.map((item) => item.querySelector(".ss-menu__label")?.textContent)).toEqual([
      "smart-log",
      "build",
      "legacy",
      "gone",
      "복사 후 실행…",
      "실행 파일 추가…",
      "실행 파일 관리…",
    ]);
    expect(items[0]).toHaveTextContent("Ubuntu · ./out/smart-log -H");
    expect(items[0]).not.toHaveAttribute("aria-disabled");
    // A command line shows its first line.
    expect(items[1]).toHaveTextContent("PowerShell · cd build …");
    // Unavailable or unlisted environments: disabled, saying why.
    expect(items[2]).toHaveAttribute("aria-disabled", "true");
    expect(items[2]).toHaveTextContent("사용할 수 없음 · cmd.exe를 찾을 수 없음");
    expect(items[3]).toHaveAttribute("aria-disabled", "true");
    expect(items[3]).toHaveTextContent("실행 환경이 목록에 없음 · ssh:deleted");
  });

  it("runs an artifact in the active workspace and selects the new tab", async () => {
    const user = userEvent.setup();
    const bodies: unknown[] = [];
    const { calls } = renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "POST /api/studio/projects/p1/artifacts/a1/run": ({ body }: { body: unknown }) => {
          bodies.push(body);
          return terminalFixture({
            id: "t7",
            title: "smart-log",
            environment: wsl,
            workspace_id: "w2",
            artifact_id: "a1",
            command: "./out/smart-log -H",
          });
        },
      }),
    });
    await screen.findByRole("tab", { name: /Ubuntu/ });
    const menu = await openMenu(user);
    await user.click(await within(menu).findByRole("menuitem", { name: /smart-log/ }));

    await waitFor(() => expect(bodies).toEqual([{ workspace_id: "w2" }]));
    expect(await screen.findByRole("tab", { name: /smart-log/, selected: true })).toBeInTheDocument();
    // No confirmation, no shell terminal opened and typed into.
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(calls.some((call) => call.method === "POST" && call.path === "/api/studio/terminals")).toBe(false);
  });

  it("says why a run failed", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "POST /api/studio/projects/p1/artifacts/a1/run": () =>
          jsonResponse({ error: { code: "environment_unavailable", message: "Ubuntu를 사용할 수 없습니다" } }, 409),
      }),
    });
    await screen.findByRole("tab", { name: /Ubuntu/ });
    const menu = await openMenu(user);
    await user.click(await within(menu).findByRole("menuitem", { name: /smart-log/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("실행 파일을 실행하지 못했습니다: Ubuntu를 사용할 수 없습니다");
  });

  it("sends the SSH connection version selected for deployment", async () => {
    const user = userEvent.setup();
    const ssh = environmentFixture({ id: "ssh:lab", kind: "ssh", location: "remote", connection_version: "selected" });
    const { calls } = renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "GET /api/studio/environments": [environmentFixture(), wsl, ssh],
        "GET /api/studio/ssh-hosts": [{ id: "lab", remote_shell: "posix" }],
        "POST /api/studio/projects/p1/artifacts/a1/deploy": () =>
          jsonResponse({ error: { code: "environment_changed", message: "SSH 접속 설정이 바뀌었습니다." } }, 409),
      }),
    });
    await screen.findByRole("tab", { name: /Ubuntu/ });
    await user.click(await within(await openMenu(user)).findByRole("menuitem", { name: "복사 후 실행…" }));
    const dialog = within(screen.getByRole("dialog", { name: "복사 후 실행" }));
    await dialog.findByRole("option", { name: /· SSH/ });
    await user.selectOptions(dialog.getByLabelText("대상 실행 환경"), ssh.id);
    await user.type(dialog.getByLabelText("대상 파일 경로"), "/tmp/run");
    await user.click(dialog.getByRole("button", { name: "복사 후 실행" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("SSH 접속 설정이 바뀌었습니다.");
    expect(calls.find((call) => call.path.endsWith("/deploy"))?.body).toMatchObject({
      connection_version: "selected", environment_id: ssh.id,
    });
  });

  it("confirms the source and WSL target, then shows an uncertain deployment without rerun", async () => {
    const user = userEvent.setup();
    const local = artifact({ id: "local", environment_id: "powershell", name: "배포 도구" });
    const bodies: unknown[] = [];
    const { calls } = renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "GET /api/studio/ssh-hosts": [],
        "GET /api/studio/projects/p1/artifacts": [local, build, smart],
        "POST /api/studio/projects/p1/artifacts/local/deploy": ({ body }: { body: unknown }) => {
          bodies.push(body);
          const deployment = {
            source_workspace_id: "w2",
            source_path: `${worktree.path}\\out\\smart-log`,
            target_environment: wsl,
            target_path: "/tmp/한글 & file",
            sha256: "a".repeat(64),
            transfer: "verified",
            execution: "unknown",
            exit_code: null,
            error: "대상에서 상태를 확인하세요.",
          };
          const terminal = terminalFixture({
            id: "deployed", title: local.name, workspace_id: "w2", environment: wsl,
            artifact_id: local.id, status: "exited", exit_code: null,
          });
          return { deployment, terminal: { ...terminal, deployment } };
        },
      }),
    });
    await screen.findByRole("tab", { name: /Ubuntu/ });
    await user.click(await within(await openMenu(user)).findByRole("menuitem", { name: "복사 후 실행…" }));
    const dialog = screen.getByRole("dialog", { name: "복사 후 실행" });
    expect(within(dialog).getByLabelText("소스 Workspace")).toHaveValue(worktree.path);
    const programs = within(dialog).getByLabelText("등록된 실행 파일");
    expect(within(programs).getAllByRole("option")).toHaveLength(2);
    expect(within(programs).queryByRole("option", { name: "build" })).not.toBeInTheDocument();
    expect(bodies).toHaveLength(0);
    await user.selectOptions(within(dialog).getByLabelText("대상 실행 환경"), wsl.id);
    await user.type(within(dialog).getByLabelText("대상 파일 경로"), "/tmp/한글 & file");
    await user.click(within(dialog).getByRole("button", { name: "복사 후 실행" }));
    expect(await screen.findByRole("tab", { name: /배포 도구/, selected: true })).toBeInTheDocument();
    expect(bodies).toEqual([{ workspace_id: "w2", environment_id: wsl.id, path: "/tmp/한글 & file" }]);
    await user.click(screen.getByText(/전송 및 체크섬 확인 완료 · 실행 결과를 알 수 없음/));
    expect(screen.getByText("a".repeat(64))).toBeVisible();
    expect(screen.queryByRole("button", { name: "다시 실행" })).not.toBeInTheDocument();
    expect(calls.some((call) => call.path.endsWith("/run"))).toBe(false);
  });

  it("shows only a disabled row without an active project", async () => {
    window.localStorage.removeItem("ssd-studio.selection");
    const user = userEvent.setup();
    const { calls } = renderStudio(<TerminalWorkspace />, { routes: routes() });
    const menu = await openMenu(user);
    const section = within(menu).getByRole("group", { name: "실행 파일" });
    const items = within(section).getAllByRole("menuitem");
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent("선택된 프로젝트가 없습니다");
    expect(items[0]).toHaveAttribute("aria-disabled", "true");
    expect(calls.some((call) => call.path.endsWith("/artifacts"))).toBe(false);
  });

  it("shows loading, then a reload row when the list failed", async () => {
    const user = userEvent.setup();
    let fail = true;
    let release: () => void = () => {};
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    renderStudio(<TerminalWorkspace />, {
      routes: routes({
        "GET /api/studio/projects/p1/artifacts": async () => {
          await pending;
          return fail ? jsonResponse({ error: { code: "internal", message: "읽지 못함" } }, 500) : [smart];
        },
      }),
    });
    await screen.findByRole("tab", { name: /Ubuntu/ });
    let menu = await openMenu(user);
    let section = within(menu).getByRole("group", { name: "실행 파일 · firmware" });
    expect(within(section).getByRole("menuitem", { name: "실행 파일 목록을 불러오는 중…" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    // Adding and managing work while the list loads.
    expect(within(section).getByRole("menuitem", { name: "실행 파일 추가…" })).not.toHaveAttribute("aria-disabled");

    await act(async () => release());
    await user.keyboard("{Escape}");
    menu = await openMenu(user);
    section = within(menu).getByRole("group", { name: "실행 파일 · firmware" });
    fail = false;
    await user.click(await within(section).findByRole("menuitem", { name: /실행 파일 목록을 불러오지 못했습니다/ }));

    menu = await openMenu(user);
    expect(await within(menu).findByRole("menuitem", { name: /smart-log/ })).toBeInTheDocument();
  });

  it("opens the add dialog with the active terminal's environment", async () => {
    const user = userEvent.setup();
    renderStudio(<TerminalWorkspace />, { routes: routes() });
    await screen.findByRole("tab", { name: /Ubuntu/ });
    const menu = await openMenu(user);
    await user.click(within(menu).getByRole("menuitem", { name: "실행 파일 추가…" }));

    const dialog = screen.getByRole("dialog", { name: "실행 파일 추가" });
    expect(dialog).toHaveTextContent("프로젝트 firmware");
    expect(within(dialog).getByLabelText("실행 환경")).toHaveValue("wsl:Ubuntu");
  });

  it("opens settings › 실행 파일 from 실행 파일 관리…", async () => {
    const user = userEvent.setup();
    const { shell } = renderStudio(<TerminalWorkspace />, { routes: routes() });
    const menu = await openMenu(user);
    await user.click(within(menu).getByRole("menuitem", { name: "실행 파일 관리…" }));
    expect(shell.openSettings).toHaveBeenCalledWith("artifacts");
  });

  it("shares one list request per change between settings and the terminal menu", async () => {
    const user = userEvent.setup();
    let list: Artifact[] = [smart];
    const { calls } = renderStudio(<MenuWithSettings />, {
      routes: routes({ "GET /api/studio/projects/p1/artifacts": () => list }),
    });
    await screen.findByRole("tab", { name: /Ubuntu/ });
    const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"));
    if (!events) throw new Error("events socket missing");
    act(() => events.open());

    const firstMenu = await openMenu(user);
    await within(firstMenu).findByRole("menuitem", { name: /smart-log/ });
    const requests = () => calls.filter(call => call.path.endsWith("/artifacts")).length;
    const before = requests();
    await user.click(screen.getByText("Show settings"));
    screen.getByRole("button", { name: "smart-log 편집" }).focus();
    expect(requests()).toBe(before);
    list = [smart, artifact({ id: "a5", name: "fio-run" })];
    act(() => events.receive({ type: "artifacts_changed", project_id: "p1" }));
    expect(screen.getByRole("button", { name: "실행 파일 추가" })).toHaveFocus();
    const menu = await openMenu(user);
    expect(await within(menu).findByRole("menuitem", { name: /fio-run/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "fio-run 편집" })).toBeInTheDocument();
    expect(requests()).toBe(before + 1);
  });

  it.each(["offline", "reconnecting"])("waits for a fresh list before editing while %s", async (mode) => {
    const user = userEvent.setup();
    let resolve!: (items: Artifact[]) => void;
    const pending = new Promise<Artifact[]>(done => { resolve = done; });
    const load = vi.fn().mockResolvedValueOnce([smart]).mockReturnValue(pending);
    renderStudio(<MenuWithSettings />, { routes: routes({ "GET /api/studio/projects/p1/artifacts": load }) });
    await within(await openMenu(user)).findByRole("menuitem", { name: /smart-log/ });
    if (mode === "reconnecting") {
      const events = FakeWebSocket.instances.find(socket => socket.url.endsWith("/api/studio/events"))!;
      load.mockResolvedValueOnce([smart]);
      await act(async () => events.open());
      act(() => events.drop());
      await waitFor(() => expect(FakeWebSocket.last()).not.toBe(events), { timeout: 3000 });
      await act(async () => FakeWebSocket.last().open());
    }
    await user.click(screen.getByText("Show settings"));
    expect(screen.queryByRole("button", { name: "smart-log 편집" })).toBeNull();
    expect(screen.queryByRole("button", { name: "smart-log 삭제" })).toBeNull();
    resolve([build]);
    await screen.findByRole("button", { name: "build 편집" });
  });

  it("closes the add dialog when its project is unregistered meanwhile", async () => {
    const user = userEvent.setup();
    let projects = [projectFixture()];
    renderStudio(<TerminalWorkspace />, {
      routes: routes({ "GET /api/studio/projects": () => projects }),
    });
    await screen.findByRole("tab", { name: /Ubuntu/ });
    const menu = await openMenu(user);
    await user.click(within(menu).getByRole("menuitem", { name: "실행 파일 추가…" }));
    expect(screen.getByRole("dialog", { name: "실행 파일 추가" })).toHaveTextContent("프로젝트 firmware");

    const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"));
    if (!events) throw new Error("events socket missing");
    act(() => events.open());
    projects = [];
    act(() => events.receive({ type: "projects_changed" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "실행 파일 추가" })).not.toBeInTheDocument());
  });
});
