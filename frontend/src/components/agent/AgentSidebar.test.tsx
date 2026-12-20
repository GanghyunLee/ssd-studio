import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import type { AgentProvider, AgentProviderCatalog, Project, Workspace } from "../../api";
import type { AgentPanelActivity } from "../../state/agentActivity";
import { useAgentProviders } from "../../state/catalog";
import { isWorkspaceGone, type WorkspaceList } from "../../state/projects";
import type { Resource } from "../../state/useResource";
import { FakeWebSocket, jsonResponse, projectFixture, renderStudio, workspaceFixture } from "../../test/harness";
import { ProjectSidebar } from "../projects/ProjectSidebar";
import { AgentSidebar, isProviderGone, keptProvider, providerGroups, prunePanels } from "./AgentSidebar";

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
    const mainRow = screen.getByRole("button", { name: "main 에이전트 작업 중" });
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
    await waitFor(() => expect(within(mainRow).getByText("에이전트가 승인이나 답변을 기다립니다")).toBeInTheDocument());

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
    await user.click(screen.getByRole("button", { name: "다른 에이전트 작업 1개 · 응답 대기 1개" }));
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

  it("chooses the provider in the model picker's tabs, keeping it open across the switch", async () => {
    const user = userEvent.setup();
    const stream = eventStream();
    let catalog: AgentProviderCatalog = {
      providers: [
        { id: "claude", label: "Claude", kind: "claude", available: true },
        { id: "qwen", label: "Qwen 로컬", kind: "local", available: true },
        { id: "llama", label: "Llama 서버", kind: "local", available: false, reason: "서버에 연결할 수 없습니다" },
        { id: "gemma", label: "Gemma", kind: "local", available: true },
        { id: "odd", label: "Odd", kind: "unknown", available: false, reason: "알 수 없는 kind" },
      ],
      config_path: "C:\\providers.yaml",
    };
    renderStudio(
      <>
        <AgentSidebar hidden={false} />
        <ReloadProviders />
      </>,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [main],
          "GET /api/studio/agent/providers": () => catalog,
          ...agentRoutes("w1", {
            "POST /agent/w1/claude/api/sessions/s-w1/messages": () => stream.response(),
          }),
          ...providerRoutes("w1", "qwen"),
          ...providerRoutes("w1", "gemma"),
        },
      },
    );

    // No provider control in the header; the chip names the provider (this runtime has no options).
    expect(await screen.findByRole("button", { name: "Claude" })).toHaveAttribute("aria-haspopup", "dialog");
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();

    // A run in the Claude panel shows on its tab.
    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "빌드해 줘{Enter}");
    act(() => stream.send({ type: "run_started", run_id: "r1", session_id: "s-w1" }));
    expect(await screen.findByRole("button", { name: "중지" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Claude" }));
    let dialog = screen.getByRole("dialog", { name: "모델 설정" });
    // Claude and Local LLM only: no made-up Codex/OpenAI tabs, unknown kinds left to Settings.
    expect(within(dialog).getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Claude", "Local LLM"]);
    expect(within(dialog).getByRole("tab", { name: "Claude · 실행 중" })).toHaveAttribute("aria-selected", "true");

    // The Local LLM tab switches to its first available one, shown in its own panel, picker open.
    await user.click(within(dialog).getByRole("tab", { name: "Local LLM" }));
    dialog = await screen.findByRole("dialog", { name: "모델 설정" });
    expect(screen.getByRole("button", { name: "Qwen 로컬" })).toHaveAttribute("aria-expanded", "true");
    expect(within(dialog).getByRole("tab", { name: "Local LLM" })).toHaveFocus();
    expect(document.querySelectorAll('[role="dialog"]')).toHaveLength(1);
    expect(document.querySelectorAll(".ss-agent__panel")).toHaveLength(2);
    expect(stream.state.cancelled).toBe(false); // the Claude run goes on, hidden

    // The group's providers, the unavailable one with its reason; picking one switches again.
    const local = within(dialog).getByRole("radiogroup", { name: "Provider" });
    expect(within(local).getByRole("radio", { name: "Qwen 로컬" })).toHaveAttribute("aria-checked", "true");
    expect(within(local).getByRole("radio", { name: "Llama 서버" })).toHaveAttribute("aria-disabled", "true");
    expect(within(local).getByRole("radio", { name: "Llama 서버" })).toHaveAccessibleDescription("서버에 연결할 수 없습니다");
    await user.click(within(local).getByRole("radio", { name: "Gemma" }));
    dialog = await screen.findByRole("dialog", { name: "모델 설정" });
    expect(screen.getByRole("button", { name: "Gemma" })).toHaveAttribute("aria-expanded", "true");
    // Picked from the list, so focus stays on that row (a tab switch focuses the tab).
    expect(
      within(within(dialog).getByRole("radiogroup", { name: "Provider" })).getByRole("radio", { name: "Gemma" }),
    ).toHaveFocus();
    expect(JSON.parse(window.localStorage.getItem("ssd-studio.agent.provider") ?? "null")).toEqual({ w1: "gemma" });
    expect(JSON.parse(window.localStorage.getItem("ssd-studio.agent.providerByKind") ?? "null")).toEqual({
      local: "gemma",
    });

    // Back to Claude (its panel and run are still there), then Local LLM again: the last one used.
    await user.click(within(dialog).getByRole("tab", { name: "Claude · 실행 중" }));
    dialog = await screen.findByRole("dialog", { name: "모델 설정" });
    expect(screen.getByRole("button", { name: "중지" })).toBeInTheDocument();
    expect(within(dialog).getByRole("tab", { name: "Claude · 실행 중" })).toHaveFocus();
    await user.click(within(dialog).getByRole("tab", { name: "Local LLM" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Gemma" })).toHaveAttribute("aria-expanded", "true"));

    // Escape closes it, focus back on the chip.
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Gemma" })).toHaveFocus();

    // A Local LLM deleted in Settings lets its idle, hidden panel go; the busy Claude panel stays.
    await user.click(screen.getByRole("button", { name: "Gemma" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("radio", { name: "Qwen 로컬" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Qwen 로컬" })).toHaveAttribute("aria-expanded", "true"));
    expect(within(screen.getByRole("dialog")).getByRole("radio", { name: "Qwen 로컬" })).toHaveFocus();
    expect(document.querySelectorAll(".ss-agent__panel")).toHaveLength(3);
    catalog = { ...catalog, providers: catalog.providers.filter((provider) => provider.id !== "gemma") };
    await user.click(screen.getByRole("button", { name: "reload providers" }));
    await waitFor(() => expect(document.querySelectorAll(".ss-agent__panel")).toHaveLength(2));
    expect(stream.state.cancelled).toBe(false);
  });

  it("keeps the shown panel while providers.yaml cannot be read", async () => {
    const user = userEvent.setup();
    const gemma: AgentProvider = {
      id: "gemma",
      label: "Gemma",
      kind: "local",
      available: false,
      reason: "서버에 연결할 수 없습니다",
      managed: true,
    };
    let catalog: AgentProviderCatalog = {
      providers: [{ id: "claude", label: "Claude", kind: "claude", available: true }, gemma],
      config_path: "C:\\providers.yaml",
    };
    const reload: { current: (() => void) | null } = { current: null };
    renderStudio(
      <>
        <AgentSidebar hidden={false} />
        <CaptureReload into={reload} />
      </>,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [main],
          "GET /api/studio/agent/providers": () => catalog,
          ...agentRoutes("w1"),
          ...providerRoutes("w1", "gemma"),
        },
      },
    );
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "초안");
    await user.click(screen.getByRole("button", { name: "Claude" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("tab", { name: "Local LLM" }));
    expect(within(screen.getByRole("dialog")).getByRole("radio", { name: "Gemma" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );

    // A syntax error: only the managed Local LLMs come back (Gemma now reachable), no Claude.
    catalog = {
      providers: [{ ...gemma, available: true, reason: null }],
      config_path: "C:\\providers.yaml",
      error: "YAML 문법 오류(3번째 줄).",
    };
    await act(async () => reload.current?.());
    await waitFor(() =>
      expect(within(screen.getByRole("dialog")).getByRole("radio", { name: "Gemma" })).not.toHaveAttribute(
        "aria-disabled",
      ),
    );
    // The Claude panel stays shown with its draft and open picker, still naming Claude.
    expect(screen.getByRole("button", { name: "Claude" })).toHaveAttribute("aria-expanded", "true");
    expect(within(screen.getByRole("dialog")).getByRole("tab", { name: "Claude" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "메시지 입력" })).toHaveValue("초안");
    expect(document.querySelectorAll(".ss-agent__panel")).toHaveLength(1);

    // Choosing Gemma still switches; the hidden, idle Claude panel is not let go meanwhile.
    await user.click(within(screen.getByRole("dialog")).getByRole("radio", { name: "Gemma" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Gemma" })).toHaveAttribute("aria-expanded", "true"));
    expect(document.querySelectorAll(".ss-agent__panel")).toHaveLength(2);
  });

  it("shows the Local LLM tab without Local LLMs and leads to Settings", async () => {
    const user = userEvent.setup();
    const { shell } = renderStudio(<AgentSidebar hidden={false} />, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": providers,
        ...agentRoutes("w1"),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Claude" }));
    const dialog = screen.getByRole("dialog", { name: "모델 설정" });
    await user.click(within(dialog).getByRole("tab", { name: "Local LLM" }));
    // Only looked at: the provider stays.
    expect(within(dialog).getByRole("tab", { name: "Local LLM" })).toHaveAttribute("aria-selected", "true");
    expect(within(dialog).getByRole("tabpanel")).toHaveTextContent("등록된 Local LLM이 없어요. 설정에서 추가하세요.");
    expect(screen.getByRole("button", { name: "Claude" })).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "Local LLM 관리" }));
    expect(shell.openSettings).toHaveBeenCalledWith("providers");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Claude" })).toHaveFocus();
  });
});

/** Hands a test the catalog's reload without a click (which would close an open popover). */
function CaptureReload({ into }: { into: { current: (() => void) | null } }) {
  into.current = useAgentProviders().reload;
  return null;
}

/** Lets a test reload the provider catalog, as Settings does after adding or deleting one. */
function ReloadProviders() {
  const { reload } = useAgentProviders();
  return (
    <button type="button" onClick={reload}>
      reload providers
    </button>
  );
}

function providerRoutes(workspaceId: string, providerId: string) {
  const base = `/agent/${workspaceId}/${providerId}/api`;
  return {
    [`GET ${base}/runtime`]: { catalog: null },
    [`GET ${base}/sessions`]: { sessions: [] },
  };
}

describe("providerGroups", () => {
  const provider = (id: string, kind: string, extra: Partial<AgentProvider> = {}): AgentProvider => ({
    id,
    label: id.toUpperCase(),
    kind,
    available: true,
    ...extra,
  });
  const busy = (providerId: string, awaitingUser: boolean): [string, AgentPanelActivity] => [
    `w1/${providerId}`,
    { running: true, awaitingUser, workspaceId: "w1", providerId },
  ];

  it("groups by kind in a fixed order with activity, reasons and the remembered provider", () => {
    const onManageLocal = () => {};
    const groups = providerGroups(
      [
        provider("oa", "openai", { available: false, reason: "API 키 없음" }),
        provider("local-b", "local"),
        provider("claude", "claude"),
        provider("mystery", "unknown", { available: false }),
        provider("codex", "codex"),
        provider("local-a", "local"),
      ],
      {
        workspaceId: "w1",
        activity: new Map([busy("claude", false), busy("local-a", true), ["w2/local-b", { running: true, awaitingUser: false, workspaceId: "w2", providerId: "local-b" }]]),
        preferredByKind: { local: "local-a" },
        onManageLocal,
      },
    );

    expect(groups.map((group) => group.label)).toEqual(["Claude", "Codex", "Local LLM", "OpenAI 호환"]);
    expect(groups.map((group) => group.providers.map((item) => item.id))).toEqual([
      ["claude"],
      ["codex"],
      ["local-b", "local-a"],
      ["oa"],
    ]);
    const [claude, , local, openai] = groups;
    expect(claude?.providers[0]?.activity).toBe("running");
    expect(local?.providers.map((item) => item.activity)).toEqual([null, "awaiting_user"]); // another workspace's run is not this one's
    expect(local?.preferred).toBe("local-a");
    expect(local?.manage).toEqual({ label: "Local LLM 관리", onSelect: onManageLocal });
    expect(openai?.providers[0]).toMatchObject({ available: false, detail: "API 키 없음" });
    expect(openai?.manage).toBeNull();
  });

  it("always has a Local LLM tab, empty with a hint, and never a made-up one", () => {
    const groups = providerGroups([provider("claude", "claude")], {
      workspaceId: "w1",
      activity: new Map(),
      preferredByKind: {},
      onManageLocal: () => {},
    });
    expect(groups.map((group) => [group.label, group.providers.length])).toEqual([
      ["Claude", 1],
      ["Local LLM", 0],
    ]);
    expect(groups[1]?.emptyText).toBe("등록된 Local LLM이 없어요. 설정에서 추가하세요.");
  });
});

describe("isProviderGone", () => {
  it("is confirmed only by a loaded catalog without it", () => {
    expect(isProviderGone(undefined, "gemma")).toBe(false);
    expect(isProviderGone(providers, "claude")).toBe(false);
    expect(isProviderGone(providers, "gemma")).toBe(true);
  });

  it("is never confirmed while providers.yaml cannot be read", () => {
    const broken: AgentProviderCatalog = { ...providers, providers: [], error: "YAML 문법 오류." };
    expect(isProviderGone(broken, "claude")).toBe(false);
  });
});

describe("keptProvider", () => {
  const claude: AgentProvider = { id: "claude", label: "Claude", kind: "claude", available: true };
  const gemma: AgentProvider = { id: "gemma", label: "Gemma", kind: "local", available: true, managed: true };
  const qwen: AgentProvider = { id: "qwen", label: "Qwen", kind: "local", available: true, managed: true };
  const panels = [{ key: "w1/claude", provider: claude }];
  const broken: AgentProviderCatalog = { providers: [qwen, gemma], config_path: "C:\\providers.yaml", error: "오류" };

  it("keeps the last shown provider while providers.yaml cannot be read", () => {
    // Missing from the list: as its mounted panel saw it; not mounted: nothing to keep.
    expect(keptProvider(broken, panels, "w1", undefined, "claude")).toBe(claude);
    expect(keptProvider(broken, panels, "w1", "claude", "claude")).toBe(claude);
    expect(keptProvider(broken, [], "w1", undefined, "claude")).toBeNull();
    // Listed: stays on it rather than the first available.
    expect(keptProvider(broken, panels, "w1", "claude", "gemma")).toBe(gemma);
  });

  it("leaves the choice to the usual pick otherwise", () => {
    expect(keptProvider({ ...broken, error: null }, panels, "w1", undefined, "claude")).toBeNull();
    expect(keptProvider(broken, panels, "w1", "qwen", "claude")).toBeNull(); // the user's choice
    expect(keptProvider(broken, panels, "w1", undefined, undefined)).toBeNull();
    const down = { ...broken, providers: [qwen, { ...gemma, available: false }] };
    expect(keptProvider(down, panels, "w1", undefined, "gemma")).toBeNull();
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
