import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentProvider, AgentProviderCatalog, Project, Workspace } from "../../api";
import type { AgentPanelActivity } from "../../state/agentActivity";
import { useAgentProviders } from "../../state/catalog";
import { isWorkspaceGone, type WorkspaceList } from "../../state/projects";
import { usePcTargets } from "../../state/selection";
import type { Resource } from "../../state/useResource";
import { FakeWebSocket, jsonResponse, projectFixture, renderStudio, runtimeFixture, workspaceFixture } from "../../test/harness";
import { ProjectSidebar } from "../projects/ProjectSidebar";
import { GeneralSettings } from "../settings/GeneralSettings";
import { SettingsDialog } from "../settings/SettingsDialog";
import { AgentSidebar, isProviderGone, keptProvider, prunePanels } from "./AgentSidebar";
import { AgentCompletions } from "./AgentCompletions";
import { providerGroups } from "./AgentProviders";
import claudeIcon from "./brands/claude.svg";
import chatgptIcon from "./brands/chatgpt.svg";
import { ReviewTargetProvider } from "./reviewTarget";
import { worktreeCommand } from "./worktreeCommand";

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

function agentRoutes(workspaceId: string, extra: Record<string, unknown> = {}, providerId = "claude") {
  const base = `/agent/${workspaceId}/${providerId}/api`;
  return {
    [`GET /api/studio/agent/models/${providerId}`]: { catalog: null },
    [`GET ${base}/sessions`]: { sessions: [] },
    [`POST ${base}/sessions`]: { id: `s-${workspaceId}`, created_at: "2026-12-18T00:00:00Z" },
    ...extra,
  };
}

function swipeConversation(direction: "left" | "right") {
  const log = screen.getByRole("log", { name: "대화 내용" });
  const clientX = direction === "left" ? 30 : 170;
  fireEvent.mouseDown(log, { button: 2, buttons: 2, clientX: 100, clientY: 50 });
  fireEvent.mouseMove(log, { buttons: 2, clientX, clientY: 50 });
  const hint = document.querySelector(".ss-agent-gesture span")?.textContent;
  fireEvent.mouseUp(log, { button: 2, clientX, clientY: 50 });
  return hint;
}

describe("AgentSidebar", () => {
  it("hides the subagent slider when automatic delegation is disabled", async () => {
    const user = userEvent.setup();
    renderStudio(<AgentSidebar hidden={false} />, { routes: {
      "GET /api/studio/projects": [projectFixture()],
      "GET /api/studio/projects/p1/workspaces": [main],
      "GET /api/studio/agent/providers": { ...providers, auto_delegate: false },
      ...agentRoutes("w1"),
    } });
    await user.click(await screen.findByRole("button", { name: "Claude" }));
    expect(within(screen.getByRole("dialog", { name: "모델 설정" })).queryByRole("slider")).toBeNull();
  });

  it("keeps a live conversation in the selected project when two registrations share a checkout", async () => {
    const user = userEvent.setup();
    const stream = eventStream();
    const { calls } = renderStudio(<><ProjectSidebar hidden={false} /><AgentSidebar hidden={false} /></>, {
      routes: {
        "GET /api/studio/projects": [projectFixture(), projectFixture({ id: "p2", name: "linked", path: feature.path })],
        "GET /api/studio/projects/p1/workspaces": [main, feature],
        "GET /api/studio/projects/p2/workspaces": [{ ...main, project_id: "p2" }, { ...feature, project_id: "p2" }],
        "GET /api/studio/agent/providers": providers,
        ...agentRoutes("w1", { "POST /agent/w1/claude/api/sessions/s-w1/messages": () => stream.response() }),
      },
    });
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    await user.type(composer, "first draft");
    const rows = screen.getAllByRole("button", { name: "main" });
    await user.click(rows[1]!);
    const second = await screen.findByRole("textbox", { name: "메시지 입력" });
    expect(second).not.toBe(composer);
    await user.type(second, "second run{Enter}");
    await waitFor(() => expect(calls.find((call) => call.path.endsWith("/messages"))?.projectId).toBe("p2"));
    act(() => stream.send({ type: "run_started", run_id: "r", session_id: "s-w1" }));
    await user.click(rows[0]!);
    expect(composer).toBeVisible();
    const marker = await screen.findByRole("button", { name: /대화 열기 · SSD Studio · linked · main/ });
    await user.click(marker);
    expect(rows[1]).toHaveAttribute("aria-current", "true");
    expect(second).toBeVisible();
  });

  it("keeps the source of a completed run until background discovery settles above the panel limit", async () => {
    const stream = eventStream();
    const user = userEvent.setup();
    let finish!: (entries: Workspace[]) => void;
    const pending = new Promise<Workspace[]>((resolve) => { finish = resolve; });
    const others = ["a", "b", "c", "d", "e"].map((id) => ({ ...feature, id, branch: id }));
    const list = [main, ...others];
    const target = { ...feature, checkout_available: true };
    const { calls } = renderStudio(<AgentCompletions reveal={vi.fn()}>
      <ProjectSidebar hidden={false} /><AgentSidebar hidden={false} />
    </AgentCompletions>, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": ({ url }: { url: URL }) =>
          url.searchParams.has("discover_checkout") ? pending :
          url.searchParams.has("verify_checkout") ? [...list, target] : list,
        "GET /api/studio/agent/providers": providers,
        "POST /api/studio/agent/worktree-target": { target_id: target.id, branch: target.branch },
        "POST /api/studio/agent/worktree-session": { session_id: "continued" },
        "GET /agent/w2/claude/api/sessions/continued": { id: "continued", messages: [
          { id: "u", role: "user", content: "이동한 작업" },
        ] },
        ...agentRoutes("w1", { "POST /agent/w1/claude/api/sessions/s-w1/messages": () => stream.response() }),
      },
    });
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "작업{Enter}");
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/messages"))).toBe(true));
    const tool = { run_id: "r1", tool_name: "Bash", call_id: "c" };
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "s-w1" });
      stream.send({ ...tool, type: "tool_call_started", arguments: JSON.stringify({ command: "git worktree add ../new" }) });
      stream.send({ ...tool, type: "tool_call_completed", is_error: false, content: "" });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    await waitFor(() => expect(calls.some((call) => call.search.includes("discover_checkout=w2"))).toBe(true));
    for (const item of others) await user.click(screen.getByRole("button", { name: `${item.branch} worktree` }));
    await act(async () => finish([...list, target]));
    await waitFor(() => expect(calls.filter((call) => call.path.endsWith("/worktree-session"))).toHaveLength(1));
    expect(screen.getByRole("button", { name: "e worktree" })).toHaveAttribute("aria-current", "true");
    await user.click(screen.getByRole("button", { name: /SSD Studio · Claude 작업 완료/ }));
    expect(await within(screen.getByRole("log")).findByText("이동한 작업")).toBeVisible();
  });

  it("keeps a verified target when discovery takes more than fifteen seconds", async () => {
    const stream = eventStream();
    const user = userEvent.setup();
    let finish!: (entries: Workspace[]) => void;
    const pending = new Promise<Workspace[]>((resolve) => { finish = resolve; });
    const { calls } = renderStudio(<><ProjectSidebar hidden={false} /><AgentSidebar hidden={false} /></>, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": ({ url }: { url: URL }) =>
          url.searchParams.get("discover_checkout") === "w2" ? pending : [main],
        "GET /api/studio/agent/providers": providers,
        "POST /api/studio/agent/worktree-target": { target_id: "w2", branch: feature.branch },
        ...agentRoutes("w1", { "POST /agent/w1/claude/api/sessions/s-w1/messages": () => stream.response() }),
      },
    });
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "작업{Enter}");
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/messages"))).toBe(true));
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const tool = { run_id: "r1", tool_name: "Bash", call_id: "c" };
      await act(async () => {
        stream.send({ type: "run_started", run_id: "r1", session_id: "s-w1" });
        stream.send({ ...tool, type: "tool_call_started", arguments: JSON.stringify({ command: "git worktree add ../new" }) });
        stream.send({ ...tool, type: "tool_call_completed", is_error: false, content: "" });
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(calls.some((call) => call.search.includes("discover_checkout=w2"))).toBe(true);
      await act(async () => vi.advanceTimersByTimeAsync(16_000));
      await act(async () => finish([main, feature]));
      expect(screen.getByRole("button", { name: /대화 열기 · .*feature\/x.*작업/ })).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it("requests verification only for relevant shell events", () => {
    const command = (value: string) => worktreeCommand("codex_shell", JSON.stringify({ command: value }));
    expect(command('powershell.exe -Command "git worktree add -b feature/x ../firmware-x main"')).toBe(true);
    expect(command("git worktree list")).toBe(false);
    expect(worktreeCommand("Read", '{"command":"git worktree add ../linked"}')).toBe(false);
  });

  it.each([
    { dev: true, removed: "none" },
    { dev: false, removed: "none" },
    { dev: true, removed: "provider" },
    { dev: false, removed: "source" },
    { dev: true, removed: "prunable" },
    { dev: true, removed: "reopened" },
  ])("follows a live worktree creation and continues in its mount (dev=$dev, removed=$removed)", async ({ dev, removed }) => {
    const user = userEvent.setup();
    const stream = eventStream();
    const next = eventStream();
    const base = dev ? "/dev-agent" : "/agent";
    const original = `${base}/w1/claude/api/sessions/s-w1`;
    const moved = `${base}/w2/claude/api/sessions/s-w2`;
    let created = false;
    let sourceGone = false;
    const removeProvider = removed === "provider";
    let catalog = providers;
    const { calls } = renderStudio(<><ProjectSidebar hidden={false} /><AgentSidebar hidden={false} dev={dev} /><ReloadProviders /></>, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": () => {
          if (sourceGone) return removed === "source" ? [feature] : [{ ...main, prunable: true }, feature];
          return created ? [main, feature] : [main];
        },
        "GET /api/studio/agent/providers": () => catalog,
        "GET /api/studio/agent/models/claude": { catalog: null },
        [`GET ${base}/w1/claude/api/sessions`]: () => ({ sessions: created ? [{
          id: "s-w1", title: "원래 요청", message_count: 1, created_at: "2026-12-18T00:00:00Z", updated_at: "2026-12-18T00:00:00Z",
        }] : [] }),
        [`GET ${base}/w2/claude/api/sessions`]: { sessions: [] },
        [`POST ${base}/w1/claude/api/sessions`]: { id: "s-w1" },
        [`POST ${original}/messages`]: () => stream.response(),
        [`POST ${original}/runs/r1/approvals/req`]: () => new Response(null, { status: 204 }),
        "POST /api/studio/agent/worktree-target": { target_id: "w2", branch: feature.branch },
        "POST /api/studio/agent/worktree-session": () => removeProvider
          ? jsonResponse({ error: { code: "provider_missing", message: "removed" } }, 409)
          : { session_id: "s-w2" },
        [`GET ${moved}`]: { id: "s-w2", messages: [{ id: "a1", role: "user", content: "원래 요청" }] },
        [`POST ${moved}/messages`]: () => next.response(),
      },
    });
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "원래 요청{Enter}");
    await waitFor(() => expect(calls.some((c) => c.path === original + "/messages")).toBe(true));
    const tool = { run_id: "r1", tool_name: "Bash", call_id: "c" };
    act(() => {
      stream.send({ type: "run_started", run_id: "r1", session_id: "s-w1" });
      stream.send({ ...tool, type: "tool_call_started", arguments: JSON.stringify({ command: "git worktree add -b feature/x ../firmware-x" }) });
      created = true;
      stream.send({ ...tool, type: "tool_call_completed", is_error: false, content: "" });
      stream.send({ type: "tool_approval_requested", run_id: "r1", request_id: "req", tool_name: "terminal_run", details: "test" });
    });
    await waitFor(() => expect(screen.getByRole("button", { name: /^feature\/x worktree/ })).toHaveAttribute("aria-current", "true"));
    expect(stream.state.cancelled).toBe(false);
    expect(calls.some((c) => c.path.endsWith("/worktree-session"))).toBe(false);
    if (removed === "prunable" || removed === "reopened") {
      if (removed === "reopened") {
        await user.click(screen.getByRole("button", { name: "main" }));
        await user.click(screen.getByRole("button", { name: "대화 기록" }));
        const dialog = screen.getByRole("dialog", { name: "대화 기록" });
        await user.click(await within(dialog).findByRole("button", { name: /원래 요청.*메시지/ }));
        expect(screen.getByRole("button", { name: "이번만 허용" })).toBeVisible();
      }
      sourceGone = true;
      await user.click(screen.getByRole("button", { name: "프로젝트 상태 새로고침" }));
      await screen.findByText("정리 필요");
      await waitFor(() => expect(calls.find((c) => c.path === original + "/messages")?.signal?.aborted).toBe(true));
      await waitFor(() => expect(screen.queryByRole("button", { name: /^대화 열기 ·/ })).toBeNull());
      if (removed === "reopened") {
        expect(await screen.findByText("Worktree 폴더가 없습니다")).toBeVisible();
        expect(calls.some((c) => c.path === original)).toBe(false);
      } else {
        expect(screen.getByRole("button", { name: "feature/x worktree" })).toHaveAttribute("aria-current", "true");
      }
      expect(calls.some((c) => c.path.endsWith("/worktree-session"))).toBe(false);
      return;
    }
    await user.click(screen.getByRole("button", { name: "main" }));
    if (removed === "source") {
      sourceGone = true;
      await user.click(screen.getByRole("button", { name: "프로젝트 상태 새로고침" }));
      await waitFor(() => expect(screen.queryByRole("button", { name: "main" })).toBeNull());
      await waitFor(() => expect(screen.queryByRole("button", { name: /^대화 열기 ·/ })).toBeNull());
      await user.click(screen.getByRole("button", { name: "feature/x worktree" }));
      expect(calls.some((c) => c.path.includes("/w2/claude/api/sessions/s-w1"))).toBe(false);
      return;
    }
    if (removeProvider) {
      catalog = { ...providers, providers: [] };
      await user.click(screen.getByRole("button", { name: "reload providers" }));
      await screen.findByText("사용할 수 있는 Provider가 없습니다");
    }
    await user.click(await screen.findByRole("button", { name: /대화 열기 · .*feature\/x.*원래 요청.*응답 대기/ }));
    expect(screen.getByRole("button", { name: "feature/x worktree" })).toHaveAttribute("aria-current", "true");
    expect(screen.getByRole("textbox", { name: "메시지 입력" })).toBeDisabled();
    await user.click(await screen.findByRole("button", { name: "이번만 허용" }));
    expect(calls.some((c) => c.path === original + "/runs/r1/approvals/req")).toBe(true);
    act(() => {
      stream.send({ type: "tool_approval_resolved", run_id: "r1", request_id: "req", resolution: "allow" });
      stream.send({ type: "run_completed", run_id: "r1" });
    });
    if (removeProvider) {
      await screen.findByText(/워크트리로 대화를 옮기지 못했습니다/);
      expect(screen.getByRole("button", { name: "main" })).toHaveAttribute("aria-current", "true");
      return;
    }
    await waitFor(() => expect(calls.some((c) => c.path === moved)).toBe(true));
    expect(calls.filter((c) => c.path.endsWith("/worktree-session"))).toMatchObject([{ body: {
      dev, project_id: "p1", workspace_id: "w1", target_id: "w2", branch: "feature/x", session_id: "s-w1", run_id: "r1",
    } }]);
    expect(await within(screen.getByRole("log", { name: "대화 내용" })).findByText("원래 요청")).toBeVisible();
    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "다음 요청{Enter}");
    await waitFor(() => expect(calls.find((c) => c.path === moved + "/messages")?.body)
      .toMatchObject({ client_context: { active_workspace_id: "w2" } }));
  });

  it.each([true, false])("follows the originating Codex request after reconnect without replaying run_started (finished=%s)", async (finished) => {
    const user = userEvent.setup();
    const stream = eventStream();
    const resumed = eventStream();
    const path = "/agent/w1/codex/api/sessions/s-w1";
    let requestId = "";
    let created = false;
    const mount = () => renderStudio(<><ProjectSidebar hidden={false} /><AgentSidebar hidden={false} /></>, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": () => created ? [main, feature] : [main],
        "GET /api/studio/agent/providers": {
          ...providers, providers: [{ id: "codex", label: "Codex", kind: "codex", available: true }],
        },
        ...agentRoutes("w1", {
          "GET /api/studio/agent/models/codex": runtimeFixture("codex", "test-model"),
          [`POST ${path}/messages`]: () => stream.response(),
          [`GET ${path}/run`]: () => ({ run: {
            client_request_id: requestId, run_id: "r1", status: finished ? "finished" : "running", reconnectable: true, first_seq: 1,
            ...(finished && { terminal: { type: "run_completed", run_id: "r1" } }),
            kind: "message", turn_id: "turn", user_message: "작업", pending_approvals: [], pending_inputs: [],
          } }),
          [`GET ${path}/runs/r1/events`]: () => created ? restored.response() : resumed.response(),
          [`GET ${path}`]: { id: "s-w1", messages: [{ id: "a1", role: "user", content: "작업" }] },
        }, "codex"),
        "POST /api/studio/agent/worktree-target": { target_id: "w2", branch: feature.branch },
        "POST /api/studio/agent/worktree-session": { session_id: "s-w2" },
        "GET /agent/w2/codex/api/sessions/s-w2": { id: "s-w2", messages: [] },
        "GET /agent/w2/codex/api/sessions/s-w2/run": { run: null },
      },
    });
    const restored = eventStream();
    const { calls, unmount } = mount();
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "작업{Enter}");
    const request = () => calls.find((call) => call.path === `${path}/messages`);
    await waitFor(() => expect(request()).toBeDefined());
    requestId = (request()!.body as { client_request_id: string }).client_request_id;
    created = finished;
    act(() => stream.close());
    if (finished) {
      await waitFor(() => expect(calls.some((call) => call.path.endsWith("/worktree-session"))).toBe(true));
      expect(calls.some((call) => call.path.endsWith("/events"))).toBe(false);
      return;
    }
    await waitFor(() => expect(calls.some((call) => call.path.endsWith("/events"))).toBe(true));
    const tool = { run_id: "r1", call_id: "c1", tool_name: "codex_shell" };
    act(() => {
      resumed.send({ ...tool, type: "tool_call_started", seq: 1, arguments: JSON.stringify({ command: "git worktree add ../firmware-x" }) });
      created = true;
      resumed.send({ ...tool, type: "tool_call_completed", seq: 2, content: "Exit code: 0", is_error: false });
    });
    await waitFor(() => expect(screen.getByRole("button", { name: /^feature\/x worktree/ })).toHaveAttribute("aria-current", "true"));
    const pending = { type: "tool_approval_requested", run_id: "r1", request_id: "req", tool_name: "terminal_run", details: "make" };
    act(() => resumed.send({ ...pending, seq: 3 }));
    await screen.findByRole("button", { name: "이번만 허용" });
    unmount();
    const reloaded = mount();
    await waitFor(() => expect(reloaded.calls.some((call) => call.path === `${path}/runs/r1/events`)).toBe(true));
    act(() => {
      restored.send({ type: "run_started", run_id: "r1", session_id: "s-w1", seq: 1 });
      restored.send({ ...pending, seq: 2 });
    });
    expect(await screen.findByRole("button", { name: "이번만 허용" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "main" })).toHaveAttribute("aria-current", "true");
    const marker = screen.getByRole("button", { name: /대화 열기 · .*main.*Codex.*응답 대기/ });
    expect(marker).toHaveAccessibleName(/Codex · 작업 · 응답 대기/);
    expect(marker.querySelector("img")).toHaveAttribute("src", chatgptIcon);
  });

  it.each(["background", "failed", "cancelled", "away", "existing", "unrelated", "changed branch", "reopened", "rejected", "recreated", "queued",
    "late removal", "late prune", "late switch", "late branch change", "late detached", "late detached change",
    "late detached stale", "late detached retry", "late rejection", "late detached restored",
    "late locked missing", "late locked", "late interrupted body", "late empty body", "late detached overlapping refresh",
    "late timeout", "late timeout refresh", "late retry changed", "late retry locked", "target removed", "target removed away", "target removed hidden",
    "target removed hidden away", "empty copy"])(
    "keeps an independent workspace selection for a %s worktree command",
    async (scenario) => {
      const user = userEvent.setup();
      const stream = eventStream();
      let created = scenario === "existing" || scenario === "recreated";
      let sourceGone = false;
      let responseSent = false;
      let validationReads = 0;
      const late = scenario.startsWith("late ");
      const root = workspaceFixture({ id: "root", branch: "trunk" });
      const source = workspaceFixture({ kind: "worktree", is_main: false, path: "D:\\work\\source" });
      const target = scenario.startsWith("late detached") ? { ...feature, branch: null } : feature;
      const changed = scenario === "late branch change" || scenario === "late detached change";
      let resolveTransfer!: (id: { session_id: string }) => void;
      const pending = new Promise<{ session_id: string }>((resolve) => { resolveTransfer = resolve; });
      let resolveValidation!: (items: Workspace[]) => void;
      const validation = new Promise<Workspace[]>((resolve) => { resolveValidation = resolve; });
      const time = "2026-12-18T00:00:00Z";
      const other = { ...feature, id: "w3", branch: "other", path: "D:\\work\\other" };
      function Panels() {
        const [selected, setSelected] = useState(true);
        return <>
          <button onClick={() => setSelected(false)}>Studio 전환</button>
          <ProjectSidebar hidden={false} />
          <AgentSidebar hidden={!selected} selected={selected} />
        </>;
      }
      const { calls } = renderStudio(<Panels />, {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": ({ url }: { url: URL }) => {
            if (scenario === "rejected" && calls.some((call) => call.path.endsWith("/worktree-session"))) {
              return [main, other, { ...target, branch: "renamed" }];
            }
            if (!late) return created ? [main, other, target] : [main, other];
            if (!sourceGone) return created ? [root, source, other, target] : [root, source, other];
            const verifying = responseSent && url.searchParams.has("verify_checkout");
            if (verifying) validationReads++;
            if (scenario.startsWith("late retry ") && responseSent) {
              if (verifying && validationReads === 1) return jsonResponse({ error: { code: "git_busy", message: "busy" } }, 503);
              if (scenario === "late retry locked") {
                return [root, other, { ...target, locked: true, checkout_available: verifying ? false : null }];
              }
              return [root, other, { ...target, branch: "changed" }];
            }
            if (verifying && scenario.startsWith("late timeout")) return validation;
            if (scenario === "late detached overlapping refresh" && responseSent) {
              return verifying ? validation : [root, other, { ...target, head: "0123456789" }];
            }
            if (validationReads === 1 && scenario === "late detached retry") {
              return jsonResponse({ error: { code: "git_busy", message: "busy" } }, 503);
            }
            if (validationReads === 1 && scenario === "late interrupted body") {
              return new Response(new ReadableStream({ start(controller) { controller.error(new TypeError("disconnected")); } }));
            }
            if (validationReads === 1 && scenario === "late empty body") return new Response("");
            if (scenario.startsWith("late locked")) {
              return [root, other, { ...target, locked: true, checkout_available: scenario === "late locked" }];
            }
            if (scenario === "late prune") return [root, { ...source, prunable: true }, other, target];
            if (scenario === "late branch change") return [root, other, { ...target, branch: "changed" }];
            if (scenario === "late detached change" || (scenario === "late detached stale" && responseSent) ||
                (scenario === "late detached restored" && !responseSent)) {
              return [root, other, { ...target, head: "0123456789" }];
            }
            return [root, other, target];
          },
          "GET /api/studio/agent/providers": providers,
          ...agentRoutes("w1", {
            "POST /agent/w1/claude/api/sessions/s-w1/messages": () => stream.response(),
            "GET /agent/w1/claude/api/sessions": () => ({ sessions: created ? [
              { id: "s-w1", title: "작업", created_at: time, updated_at: time, message_count: 1 },
            ] : [] }),
          }),
          ...agentRoutes("w3"),
          ...agentRoutes("w2", {
            "GET /agent/w2/claude/api/sessions/continued": {
              id: "continued", messages: [{ id: "m1", role: "user", content: "이어진 대화" }],
            },
          }),
          "POST /api/studio/agent/worktree-target": { target_id: "w2", branch: scenario === "changed branch" ? null : target.branch,
            fresh: scenario === "recreated" },
          "POST /api/studio/agent/worktree-session": () => scenario === "late rejection"
            ? pending.then(() => jsonResponse({ error: { code: "conflict", message: "source removed" } }, 409))
            : scenario === "empty copy" ? new Response("")
            : scenario === "reopened" || late || scenario.startsWith("target removed") ? pending
            : scenario === "rejected" ? jsonResponse({ error: { code: "conflict", message: "branch changed" } }, 409)
            : { session_id: "continued" },
        },
      });
      await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "작업{Enter}");
      await waitFor(() => expect(calls.some((c) => c.path.endsWith("/messages"))).toBe(true));
      if (scenario === "background") await user.click(screen.getByRole("button", { name: "other worktree" }));
      if (scenario === "queued") {
        await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "원래 폴더에서 계속{Enter}");
        await screen.findByRole("button", { name: "1번 예약 취소" });
      }
      const tool = { run_id: "r", call_id: "c1", tool_name: "codex_shell" };
      act(() => {
        stream.send({ type: "run_started", run_id: "r", session_id: "s-w1" });
        stream.send({ ...tool, type: "tool_call_started", arguments: JSON.stringify({
          command: scenario === "unrelated" ? "git status" : "git worktree add ../firmware-x",
        }) });
        created = true;
        stream.send({ ...tool, type: "tool_call_completed", content: scenario === "failed" ? "Exit code: 1" : "Exit code: 0", is_error: false });
      });
      const button = await screen.findByRole("button", { name: target.branch ? /^feature\/x worktree/ : /^HEAD abcdef1 worktree/ }, { timeout: 3000 });
      const cancelled = scenario === "cancelled" || scenario === "away";
      if (scenario === "queued") {
        await waitFor(() => expect(calls.some((call) => call.path.endsWith("/worktree-target"))).toBe(true));
        expect(screen.getByRole("button", { name: "main" })).toHaveAttribute("aria-current", "true");
        expect(screen.getByRole("button", { name: /대화 열기 · .*main.*실행 중/ })).toBeVisible();
        expect(screen.getByRole("button", { name: "1번 예약 취소" })).toBeVisible();
        return;
      }
      if (cancelled || scenario === "recreated") await waitFor(() => expect(button).toHaveAttribute("aria-current", "true"));
      if (scenario === "recreated") return;
      if (scenario === "away") await user.click(screen.getByRole("button", { name: "other worktree" }));
      act(() => stream.send({ type: cancelled ? "run_cancelled" : "run_completed", run_id: "r" }));
      await screen.findByRole("button", { name: "에이전트 작업 1개" });
      if (scenario === "away") {
        await user.click(screen.getByRole("button", { name: "main" }));
        expect(await within(screen.getByRole("log", { name: "대화 내용" })).findByText("작업")).toBeVisible();
      }
      const switched = () => calls.some((c) => c.path.endsWith("/worktree-session"));
      if (scenario.startsWith("target removed") || scenario === "empty copy") {
        const away = scenario.endsWith(" away");
        if (scenario === "empty copy") {
          await screen.findByText(/이어갈 대화 ID를 확인할 수 없습니다/);
        } else {
          await waitFor(() => expect(switched()).toBe(true));
          if (scenario.includes("hidden")) await user.click(screen.getByRole("button", { name: "Studio 전환" }));
          created = false;
          await user.click(screen.getByRole("button", { name: "프로젝트 상태 새로고침" }));
          await waitFor(() => expect(button).not.toBeInTheDocument());
          if (away) await user.click(screen.getByRole("button", { name: "other worktree" }));
          await act(async () => resolveTransfer({ session_id: "continued" }));
          await screen.findByText(/대상 워크트리가 바뀌었습니다/);
        }
        expect(calls.filter((c) => c.path.endsWith("/worktree-session"))).toHaveLength(1);
        if (scenario === "target removed hidden") {
          expect(screen.getByRole("button", { name: "main" })).not.toHaveAttribute("aria-current", "true");
          return;
        }
        const selected = screen.getByRole("button", { name: away ? "other worktree" : "main" });
        await waitFor(() => expect(selected).toHaveAttribute("aria-current", "true"));
        if (!away) expect(await within(screen.getByRole("log", { name: "대화 내용" })).findByText("작업")).toBeVisible();
        return;
      }
      if (late) {
        await waitFor(() => expect(switched()).toBe(true));
        sourceGone = true;
        await user.click(screen.getByRole("button", { name: "프로젝트 상태 새로고침" }));
        if (scenario === "late prune") await screen.findByText("정리 필요");
        else await waitFor(() => expect(screen.queryByRole("button", { name: "main worktree" })).toBeNull());
        expect(screen.getByRole("button", { name: "trunk" })).toBeVisible();
        await screen.findByText(scenario === "late locked missing" ? "워크트리를 사용할 수 없습니다" : "대화를 옮기는 중…");
        if (scenario === "late switch") await user.click(screen.getByRole("button", { name: "other worktree" }));
        responseSent = true;
        if (scenario.startsWith("late retry ")) {
          vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
          try {
            await act(async () => {
              resolveTransfer({ session_id: "continued" });
              await vi.advanceTimersByTimeAsync(100);
            });
            if (scenario === "late retry locked") {
              const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"));
              const listings = () => calls.filter((call) => call.path.endsWith("/workspaces") && !call.search).length;
              const before = listings();
              await act(async () => { events!.receive({ type: "projects_changed" }); });
              expect(listings()).toBeGreaterThan(before);
              expect(screen.getByText("잠김")).toBeInTheDocument();
              expect(validationReads).toBe(1);
            }
            await act(async () => { fireEvent.click(screen.getByRole("button", { name: "프로젝트 상태 새로고침" })); });
            expect(validationReads).toBe(2);
            expect(screen.getByText(/대상 워크트리가 바뀌었습니다/)).toBeVisible();
            await act(async () => { await vi.advanceTimersByTimeAsync(150); });
          } finally {
            vi.useRealTimers();
          }
          expect(validationReads).toBe(2);
          expect(screen.getByText(/대상 워크트리가 바뀌었습니다/)).toBeVisible();
          return;
        }
        if (scenario.startsWith("late timeout")) {
          const refresh = scenario === "late timeout refresh";
          vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
          try {
            await act(async () => {
              resolveTransfer({ session_id: "continued" });
              await vi.advanceTimersByTimeAsync(59_999);
              expect(validationReads).toBe(1);
              await vi.advanceTimersByTimeAsync(1);
              expect(validationReads).toBe(2);
              await vi.advanceTimersByTimeAsync(119_999);
              expect(validationReads).toBe(2);
              await vi.advanceTimersByTimeAsync(1);
              expect(validationReads).toBe(3);
              await vi.advanceTimersByTimeAsync(179_999);
            });
            expect(screen.getByText("대화를 옮기는 중…")).toBeVisible();
            if (refresh) {
              await act(async () => { fireEvent.click(screen.getByRole("button", { name: "프로젝트 상태 새로고침" })); });
            }
            await act(async () => { await vi.advanceTimersByTimeAsync(1); });
          } finally {
            vi.useRealTimers();
          }
          expect(validationReads).toBe(refresh ? 4 : 3);
          const checks = calls.filter((c) => c.search.includes("verify_checkout=w2"));
          expect(checks).toHaveLength(validationReads);
          expect(checks.every((c) => c.signal?.aborted)).toBe(true);
          expect(calls.filter((c) => c.path.endsWith("/worktree-session"))).toHaveLength(1);
          expect(screen.getByText(/워크트리 확인 시간이 초과되었습니다/)).toBeVisible();
          expect(screen.queryByText("대화를 옮기는 중…")).toBeNull();
          await act(async () => resolveValidation([root, other, target]));
          expect(calls.some((c) => c.path.endsWith("/sessions/continued"))).toBe(false);
          return;
        }
        await act(async () => resolveTransfer({ session_id: "continued" }));
        expect(calls.filter((c) => c.path.endsWith("/worktree-session"))).toHaveLength(1);
        if (scenario === "late detached overlapping refresh") {
          await waitFor(() => expect(validationReads).toBe(1));
          await user.click(screen.getByRole("button", { name: "프로젝트 상태 새로고침" }));
          await screen.findByRole("button", { name: /^HEAD 0123456 worktree/ });
          await screen.findByText(/대상 워크트리가 바뀌었습니다/);
          expect(screen.queryByText("대화를 옮기는 중…")).toBeNull();
          await act(async () => resolveValidation([root, other, target]));
          expect(screen.getByRole("button", { name: /^HEAD 0123456 worktree/ })).toBeVisible();
          expect(calls.some((c) => c.path.endsWith("/sessions/continued"))).toBe(false);
          return;
        }
        if (scenario === "late rejection") await screen.findByText(/워크트리로 대화를 옮기지 못했습니다/);
        if (scenario === "late detached stale" || scenario === "late locked missing" || changed) {
          await screen.findByText(/대상 워크트리가 바뀌었습니다/);
        }
        if (scenario === "late rejection" || scenario === "late detached stale" || scenario === "late locked missing" || changed) {
          expect(screen.queryByText("대화를 옮기는 중…")).toBeNull();
          expect(calls.some((c) => c.path.endsWith("/sessions/continued"))).toBe(false);
          return;
        }
        if (scenario === "late switch") {
          expect(screen.getByRole("button", { name: "other worktree" })).toHaveAttribute("aria-current", "true");
          await user.click(button);
        }
        const log = await screen.findByRole("log", { name: "대화 내용" });
        expect(await within(log).findByText("이어진 대화")).toBeVisible();
        expect(calls.find((call) => call.path.endsWith("/sessions/continued"))?.projectId).toBe("p1");
        if (["late detached retry", "late interrupted body", "late empty body"].includes(scenario)) expect(validationReads).toBe(2);
        expect(calls.filter((c) => c.path.endsWith("/worktree-session"))).toHaveLength(1);
        expect(button).toHaveAttribute("aria-current", "true");
        return;
      }
      if (scenario === "rejected") {
        await screen.findByRole("button", { name: "renamed worktree" });
        expect(calls.filter((call) => call.path.endsWith("/worktree-session"))).toHaveLength(1);
        await waitFor(() => expect(screen.getByRole("button", { name: "main" })).toHaveAttribute("aria-current", "true"));
        expect(await within(screen.getByRole("log", { name: "대화 내용" })).findByText("작업")).toBeVisible();
        return;
      }
      if (scenario === "reopened") {
        await waitFor(() => expect(switched()).toBe(true));
        await user.click(screen.getByRole("button", { name: "main" }));
        await user.click(screen.getByRole("button", { name: "대화 기록" }));
        const dialog = screen.getByRole("dialog", { name: "대화 기록" });
        await user.click(await within(dialog).findByRole("button", { name: /작업.*메시지/ }));
        await user.click(screen.getByRole("button", { name: "other worktree" }));
        await act(async () => resolveTransfer({ session_id: "continued" }));
        await user.click(screen.getByRole("button", { name: "main" }));
        expect(await within(screen.getByRole("log", { name: "대화 내용" })).findByText("작업")).toBeVisible();
        return;
      }
      if (scenario === "background") await waitFor(() => expect(switched()).toBe(true));
      else expect(switched()).toBe(false);
      const name = scenario === "background" ? "other worktree" : "main";
      await waitFor(() => expect(screen.getByRole("button", { name })).toHaveAttribute("aria-current", "true"));
    },
  );

  beforeEach(() => {
    FakeWebSocket.reset();
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
  });

  it.each([
    { remembered: undefined, available: true, label: "Codex" },
    { remembered: "claude", available: true, label: "Claude" },
    { remembered: undefined, available: false, label: "Claude" },
  ])("opens $label with saved choice $remembered and Codex available=$available", async ({ remembered, available, label }) => {
    const user = userEvent.setup();
    const choiceKey = "ssd-studio.agent.provider";
    const savedChoices = remembered ? JSON.stringify({ w1: remembered }) : null;
    if (savedChoices) window.localStorage.setItem(choiceKey, savedChoices);
    window.localStorage.setItem("ssd-studio.agent.sessions", JSON.stringify({ "w1/claude": "saved-claude" }));
    renderStudio(<AgentSidebar hidden={false} />, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": {
          ...providers,
          providers: [...providers.providers, { id: "codex", label: "Codex", kind: "codex", available }],
        },
        ...agentRoutes("w1", {
          "GET /agent/w1/claude/api/sessions/saved-claude": {
            id: "saved-claude", messages: [{ role: "user", id: "saved", content: "저장된 대화" }],
          },
        }),
        ...providerRoutes("w1", "codex"),
      },
    });

    if (label === "Claude") {
      const log = within(await screen.findByRole("log", { name: "대화 내용" }));
      expect(await log.findByText("저장된 대화")).toBeVisible();
    }
    const panel = await screen.findByRole("region", { name: `${label} 에이전트` });
    const logo = label === "Claude" ? claudeIcon : chatgptIcon;
    const sidebar = screen.getByRole("complementary", { name: "에이전트" });
    expect(sidebar.querySelector(".ss-agent__bar img")).toHaveAttribute("src", logo);
    expect(panel.querySelector(".alc-brand img")).toHaveAttribute("src", logo);
    await user.click(await screen.findByRole("button", { name: label }));
    const dialog = await screen.findByRole("dialog", { name: "모델 설정" });
    expect(within(dialog).getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Codex", "Claude", "Local LLM"]);
    expect(within(dialog).getByRole("tab", { name: "Codex" }).querySelector("img")).toHaveAttribute("src", chatgptIcon);
    expect(within(dialog).getByRole("tab", { name: label })).toHaveAttribute("aria-selected", "true");
    expect(window.localStorage.getItem(choiceKey)).toBe(savedChoices);
  });

  it.each([
    { id: "claude", label: "Claude", kind: "claude" },
    { id: "qwen", label: "Qwen 로컬", kind: "local" },
  ])("runs two $kind worktrees and scopes approval, cancellation and results to their chats", async (provider) => {
    const user = userEvent.setup();
    const a = eventStream();
    const b = eventStream();
    const second = { ...feature, id: "w3", branch: "feature/y", path: "D:\\work\\firmware-y" };
    const pathA = `/agent/w2/${provider.id}/api/sessions/s-w2`;
    const pathB = `/agent/w3/${provider.id}/api/sessions/s-w3`;
    const approval = `${pathA}/runs/ra/approvals/req`;
    const answer = `${pathB}/runs/rb/inputs/req`;
    let created = false;
    window.localStorage.setItem("ssd-studio.agent.provider", JSON.stringify({ w2: provider.id }));
    const { calls } = renderStudio(
      <>
        <ProjectSidebar hidden={false} />
        <AgentSidebar hidden={false} />
      </>,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": () => created ? [main, feature, second] : [main, feature],
          "POST /api/studio/projects/p1/worktrees": () => {
            created = true;
            return second;
          },
          "GET /api/studio/agent/providers": provider.kind === "local"
            ? { ...providers, providers: [...providers.providers, { ...provider, available: true }] }
            : providers,
          ...agentRoutes("w1"),
          ...agentRoutes("w2", {
            [`POST ${pathA}/messages`]: () => a.response(),
            [`POST ${approval}`]: () => new Response(null, { status: 204 }),
            [`POST ${pathA}/cancel`]: { cancelled: true },
            [`GET ${pathA}`]: { id: "s-w2", messages: [] },
          }, provider.id),
          ...agentRoutes("w3", {
            [`POST ${pathB}/messages`]: () => b.response(),
            [`POST ${answer}`]: () => new Response(null, { status: 204 }),
          }, provider.id),
        },
      },
    );
    const menu = async () => {
      await user.click(screen.getByRole("button", { name: /^에이전트 작업/ }));
      return within(screen.getByRole("menu"));
    };
    const controls = () => calls.filter(({ path }) => /\/(approvals|inputs)\/|\/cancel$/.test(path));
    const messages = () => calls.filter(({ path }) => path.endsWith("/messages"));

    await user.click(await screen.findByRole("button", { name: "feature/x worktree" }));
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "작업 A{Enter}");
    await waitFor(() => expect(messages()).toHaveLength(1));
    act(() => a.send({ type: "run_started", run_id: "ra", session_id: "s-w2" }));

    await user.click((await menu()).getByRole("menuitem", { name: /새 Worktree에서 작업/ }));
    const dialog = screen.getByRole("dialog", { name: "새 Worktree" });
    await user.type(within(dialog).getByLabelText("새 브랜치 이름"), "feature/y");
    await user.click(within(dialog).getByRole("button", { name: "만들기" }));
    expect(await screen.findByRole("button", { name: "feature/y worktree" })).toHaveAttribute("aria-current", "true");
    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "작업 B{Enter}");
    await waitFor(() => expect(messages()).toHaveLength(2));
    expect(messages()).toMatchObject([
      { path: `${pathA}/messages`, body: { content: "작업 A", client_context: { active_workspace_id: "w2" } } },
      { path: `${pathB}/messages`, body: { content: "작업 B", client_context: { active_workspace_id: "w3" } } },
    ]);
    act(() => {
      b.send({ type: "run_started", run_id: "rb", session_id: "s-w3" });
      a.send({ type: "tool_approval_requested", run_id: "ra", request_id: "req", tool_name: "terminal_run", details: "make A" });
      b.send({ type: "text_delta", run_id: "rb", text: "B 진행 중" });
    });
    expect(await screen.findByText("B 진행 중")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "firmware" }));
    expect(screen.getAllByRole("button", { name: /^대화 열기 ·/ })).toHaveLength(2);
    const marker = screen.getByRole("button", { name: /대화 열기 · .*feature\/x.*작업 A.*응답 대기/ });
    if (provider.kind === "local") expect(marker.querySelector(".lucide-cpu")).toBeInTheDocument();
    await user.click(marker);
    expect(screen.getByRole("button", { name: "firmware" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: "이번만 허용" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: /대화 열기 · .*작업 B.*실행 중/ }));
    const tasks = await menu();
    const rowA = tasks.getByRole("menuitem", { name: /firmware · feature\/x/ });
    expect(rowA).toHaveTextContent(`${provider.label} · 응답 대기`);
    const rowB = tasks.getByRole("menuitem", { name: /firmware · feature\/y/ });
    expect(rowB).toHaveTextContent(`${provider.label} · 실행 중`);
    expect(rowB).toHaveTextContent("현재");
    await user.click(rowA);
    expect(screen.getByText("B 진행 중")).not.toBeVisible();
    expect(controls()).toHaveLength(0);
    expect([a.state.cancelled, b.state.cancelled]).toEqual([false, false]);
    await user.click(await screen.findByRole("button", { name: "이번만 허용" }));
    expect(controls()).toMatchObject([{ path: approval, body: { decision: "allow" } }]);
    act(() => a.send({ type: "tool_approval_resolved", run_id: "ra", request_id: "req", resolution: "allow" }));
    await screen.findByRole("button", { name: "에이전트 작업 2개 · 실행 중 2개" });
    // B asks a question in the background. Cancelling A must leave B's card actionable.
    const question = {
      question: "빌드 대상은?",
      header: "대상",
      options: [{ label: "debug", description: "디버그" }, { label: "release", description: "배포" }],
      multiSelect: false,
    };
    act(() => b.send({
      type: "user_input_requested", run_id: "rb", request_id: "req", call_id: "c",
      tool_name: "AskUserQuestion", request: { kind: "ask_user_question", questions: [question] },
      expires_at: null,
    }));
    await screen.findByRole("button", { name: /실행 중 1개 · 응답 대기 1개/ });
    await user.click(screen.getByRole("button", { name: "중지" }));
    expect(controls().map((call) => call.path)).toEqual([approval, `${pathA}/cancel`]);
    expect(b.state.cancelled).toBe(false);
    expect(messages()[1]?.signal?.aborted).toBe(false);
    await user.click((await menu()).getByRole("menuitem", { name: /feature\/y.*응답 대기/ }));
    const card = await screen.findByRole("region", { name: /질문이 있어요/ });
    await user.click(within(card).getByRole("radio", { name: /debug/ }));
    await user.click(within(card).getByRole("button", { name: "답변 보내기" }));
    expect(controls()[2]).toMatchObject({ path: answer, body: { action: "answer", answers: { "빌드 대상은?": "debug" } } });
    await user.click((await menu()).getByRole("menuitem", { name: /feature\/x.*취소/ }));
    act(() => {
      b.send({ type: "user_input_resolved", run_id: "rb", request_id: "req", resolution: "answered" });
      b.send({ type: "message_completed", run_id: "rb", message: { id: "m", role: "assistant", content: "B 결과", tool_calls: [] } });
      b.send({ type: "run_completed", run_id: "rb" });
    });
    await screen.findByRole("button", { name: "에이전트 작업 2개" });
    const results = await menu();
    expect(results.getByRole("menuitem", { name: /feature\/x/ })).toHaveTextContent("취소");
    await user.click(results.getByRole("menuitem", { name: /feature\/y.*완료/ }));
    expect(await screen.findByText("B 결과")).toBeVisible();
    expect(messages()).toHaveLength(2);
    expect(controls()).toHaveLength(3);
  }, 15000);

  it("navigates adjacent history entries in server order and returns to the unsent draft", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/claude/api/sessions";
    const time = "2026-12-18T00:00:00Z";
    const history = ["20", "3"].map((id) => ({
      id, title: null, created_at: time, updated_at: time, message_count: 1,
    }));
    let requests = 0;
    let finishOlderRequest!: () => void;
    const { calls } = renderStudio(
      <ReviewTargetProvider onReveal={() => {}}><AgentSidebar hidden={false} /></ReviewTargetProvider>,
      { routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": providers,
        ...agentRoutes("w1", {
          [`GET ${base}`]: () => ++requests === 2
            ? new Promise((resolve) => { finishOlderRequest = () => resolve({ sessions: [] }); })
            : { sessions: history },
          ...Object.fromEntries(history.map(({ id }) => [`GET ${base}/${id}`, {
            id, messages: [{ id, role: "user", content: `대화 본문 ${id}` }],
          }])),
        }),
      } },
    );
    const input = () => screen.getByRole("textbox", { name: "메시지 입력" });
    const log = () => within(screen.getByRole("log", { name: "대화 내용" }));
    await waitFor(() => expect(input()).toBeEnabled());
    await user.type(input(), "미전송 초안");
    expect(swipeConversation("right")).toBeUndefined();
    expect(swipeConversation("left")).toBe("이전 대화");
    expect(await log().findByText("대화 본문 20")).toBeVisible();
    expect(swipeConversation("left")).toBe("이전 대화");
    expect(await log().findByText("대화 본문 3")).toBeVisible();
    // The hidden panel's stale list must not replace the newer visible panel's list.
    expect(requests).toBe(3);
    await act(async () => finishOlderRequest());
    expect(swipeConversation("left")).toBeUndefined();
    expect(log().getByText("대화 본문 3")).toBeVisible();
    expect(swipeConversation("right")).toBe("다음 대화");
    expect(log().getByText("대화 본문 20")).toBeVisible();
    expect(swipeConversation("right")).toBe("다음 대화");
    expect(input()).toHaveValue("미전송 초안");
    expect(screen.getByRole("heading", { name: "에이전트" })).toHaveFocus();
    expect(calls.filter(({ path }) => path === `${base}/20`)).toHaveLength(1);
    expect(calls.some(({ method, path }) => method === "POST" && path.startsWith(base))).toBe(false);
  });

  it("keeps a child transcript out of both gesture directions after opening it", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/claude/api/sessions";
    let releaseSessionList!: () => void;
    const sessionListReady = new Promise<void>((resolve) => { releaseSessionList = resolve; });
    const { calls } = renderStudio(
      <ReviewTargetProvider onReveal={() => {}}><AgentSidebar hidden={false} /></ReviewTargetProvider>,
      { routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": providers,
        ...agentRoutes("w1", {
          [`GET ${base}`]: async () => {
            await sessionListReady;
            return { sessions: [{ id: "recent" }, { id: "older" }] };
          },
          [`GET ${base}/recent`]: {
            id: "recent", messages: [{ id: "u", role: "user", content: "최근 요청" }],
            subagents: [{ id: "child", status: "completed", source: "delegation", label: "리뷰", turn_id: "u" }],
          },
          [`GET ${base}/child`]: {
            id: "child", delegation: { parent_session_id: "recent" },
            messages: [{ id: "c", role: "user", content: "자식 요청" }],
          },
          [`GET ${base}/older`]: { id: "older", messages: [{ id: "o", role: "user", content: "이전 요청" }] },
        }),
      } },
    );
    const log = () => within(screen.getByRole("log", { name: "대화 내용" }));
    await waitFor(() => expect(screen.getByRole("textbox", { name: "메시지 입력" })).toBeEnabled());
    await waitFor(() => expect(calls.some(({ method, path }) => method === "GET" && path === base)).toBe(true));
    await act(async () => releaseSessionList());
    expect(swipeConversation("left")).toBe("이전 대화");
    await user.click(await log().findByText("맡기기"));
    await user.click(screen.getByRole("button", { name: "리뷰 실행 기록 열기" }));
    expect(await screen.findByText("자식 요청", { selector: "article" })).toBeVisible();
    await user.keyboard("{Escape}");
    expect(swipeConversation("left")).toBe("이전 대화");
    expect(await log().findByText("이전 요청")).toBeVisible();
    expect(swipeConversation("right")).toBe("다음 대화");
    expect(await log().findByText("최근 요청")).toBeVisible();
    expect(calls.filter(({ path }) => path === `${base}/child`)).toHaveLength(1);
  });

  it("keeps draft order across eviction and preserves an image-only draft", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/claude/api/sessions";
    const time = "2026-12-18T00:00:00Z";
    const saved = { id: "saved", title: "기준 대화", created_at: time, updated_at: time, message_count: 1 };
    renderStudio(<ReviewTargetProvider onReveal={() => {}}><AgentSidebar hidden={false} /></ReviewTargetProvider>, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": providers,
        ...agentRoutes("w1", {
          [`GET ${base}`]: { sessions: [saved] },
          [`GET ${base}/saved`]: { id: "saved", messages: [{ id: "msg", role: "user", content: saved.title }] },
        }),
      },
    });
    const input = () => screen.getByRole("textbox", { name: "메시지 입력" });
    await waitFor(() => expect(input()).toBeEnabled());
    const first = input();
    for (const value of ["A", "B", "C", "D"]) {
      await user.type(input(), value);
      await user.click(screen.getByRole("button", { name: "대화 기록" }));
      const dialog = within(screen.getByRole("dialog", { name: "대화 기록" }));
      await user.click(await dialog.findByRole("button", { name: /기준 대화.*메시지/ }));
      await user.click(screen.getByRole("button", { name: "새 대화" }));
    }
    expect(first).not.toBeInTheDocument();
    const png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
    const file = new File([Uint8Array.from(atob(png), (c) => c.charCodeAt(0))], "screen.png", { type: "image/png" });
    fireEvent.paste(input(), { clipboardData: { files: [file] } });
    const image = await screen.findByAltText("첨부 이미지 1");
    for (const value of ["D", "C", "B", "A"]) {
      expect(swipeConversation("left")).toBe("이전 대화");
      expect(input()).toHaveValue(value);
    }
    expect(image).not.toBeVisible();
    for (const value of ["B", "C", "D", ""]) {
      expect(swipeConversation("right")).toBe("다음 대화");
      expect(input()).toHaveValue(value);
    }
    expect(image).toBeVisible();
    expect(swipeConversation("right")).toBeUndefined();
  }, 15000);

  it("keeps a running panel when its provider becomes unavailable and its neighbor is idle", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/claude/api/sessions";
    const stream = eventStream();
    let catalog = providers;
    const { calls } = renderStudio(<><AgentSidebar hidden={false} /><ReloadProviders /></>, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": () => catalog,
        ...agentRoutes("w1", {
          [`GET ${base}`]: { sessions: [{ id: "older", title: "예전 대화" }] },
          [`POST ${base}/s-w1/messages`]: () => stream.response(),
        }),
        ...providerRoutes("w1", "codex"),
      },
    });
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "진행 중인 작업{Enter}");
    await waitFor(() => expect(calls.some(({ path }) => path.endsWith("/messages"))).toBe(true));
    act(() => stream.send({ type: "run_started", run_id: "r", session_id: "s-w1" }));
    await screen.findByRole("button", { name: /에이전트 작업 1개/ });
    catalog = { ...providers, providers: [
      { ...providers.providers[0]!, available: false },
      { id: "codex", label: "Codex", kind: "codex", available: true },
    ] };
    await user.click(screen.getByRole("button", { name: "reload providers" }));
    expect(swipeConversation("left")).toBeUndefined();
    expect(within(screen.getByRole("log")).getByText("진행 중인 작업")).toBeVisible();
    expect(calls.some(({ path }) => path.includes("/codex/") || path.endsWith("/older"))).toBe(false);
    expect(stream.state.cancelled).toBe(false);
    act(() => stream.close());
  });

  it("previews right drags and applies them only on release to the visible conversation", async () => {
    const otherSessions = { "w1/codex": "other-provider", "w2/claude": "other-workspace" };
    window.localStorage.setItem("ssd-studio.agent.sessions", JSON.stringify({
      "w1/claude": "saved", "w1/claude/previous": "older", ...otherSessions,
    }));
    const { calls } = renderStudio(<><AgentSidebar hidden={false} /><GeneralSettings /></>, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": providers,
        ...agentRoutes("w1", {
          "GET /agent/w1/claude/api/sessions/saved": {
            id: "saved", messages: [{ role: "assistant", id: "m1", content: "저장된 답변", tool_calls: [] }],
          },
        }),
      },
    });
    const panel = screen.getByRole("complementary", { name: "에이전트" });
    const answer = await within(panel).findByText("저장된 답변");
    const list = within(panel).getByRole("log").closest<HTMLElement>(".alc-messages")!;
    Object.defineProperty(list, "scrollHeight", { value: 700 });
    const start = () => fireEvent.mouseDown(answer, { button: 2, buttons: 2, clientX: 50, clientY: 50 });
    const move = (clientX: number, clientY: number) => fireEvent.mouseMove(list, { buttons: 2, clientX, clientY });
    const release = (clientX: number, clientY: number) => {
      fireEvent.mouseUp(list, { button: 2, clientX, clientY });
      return fireEvent.contextMenu(panel, { button: 2 });
    };
    // chat-ui mounts the full-screen image viewer inside the chat panel.
    const viewer = document.createElement("dialog");
    viewer.open = true;
    list.parentElement!.append(viewer);
    fireEvent.mouseDown(viewer, { button: 2, buttons: 2, clientX: 50, clientY: 50 });
    fireEvent.mouseMove(viewer, { buttons: 2, clientX: 50, clientY: 110 });
    fireEvent.mouseUp(viewer, { button: 2, clientX: 110, clientY: 110 });
    expect(fireEvent.contextMenu(viewer, { button: 2 })).toBe(true);
    expect(answer).toBeVisible();
    viewer.remove();

    start();
    move(52, 53);
    expect(release(52, 53)).toBe(true);
    start();
    move(95, 95);
    release(140, 140);
    start();
    move(50, 110);
    move(100, 110);
    release(58, 110);
    start();
    move(52, 110);
    move(110, 110);
    const composer = within(panel).getByRole("textbox", { name: "메시지 입력" });
    const handleKey = vi.fn();
    composer.addEventListener("keydown", handleKey, { once: true });
    expect(fireEvent.keyDown(composer, { key: "Escape" })).toBe(false);
    expect(handleKey).not.toHaveBeenCalled();
    release(110, 110);
    fireEvent.keyDown(composer, { key: "Escape" });
    expect(handleKey).toHaveBeenCalledOnce();
    start();
    move(50, 110);
    fireEvent.mouseLeave(panel);
    release(110, 110);
    expect(answer).toBeVisible();
    expect(list.scrollTop).toBe(0);

    start();
    move(58, 110);
    move(72, 230);
    expect(within(panel).getByText("최신 메시지로 이동")).toBeInTheDocument();
    expect(list.scrollTop).toBe(0);
    expect(release(72, 230)).toBe(false);
    expect(list.scrollTop).toBe(700);
    list.scrollTop = 0;

    const toggle = screen.getByRole("checkbox", { name: "마우스 제스처" });
    expect(toggle).toBeChecked();
    fireEvent.click(toggle);
    expect(JSON.parse(window.localStorage.getItem("ssd-studio.preferences")!)).toMatchObject({ mouseGestures: false });
    start();
    move(50, 110);
    expect(release(110, 110)).toBe(true);
    expect(answer).toBeVisible();
    fireEvent.click(toggle);

    start();
    move(53, 98);
    move(57, 107);
    move(75, 110);
    move(116, 109);
    expect(within(panel).getByText("새 대화")).toBeInTheDocument();
    expect(answer).toBeVisible();
    expect(release(118, 109)).toBe(false);
    expect(list.scrollTop).toBe(0);
    expect(answer).not.toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem("ssd-studio.agent.sessions")!)).toEqual(otherSessions);
    expect(within(panel).queryByRole("button", { name: "에이전트 대화" })).not.toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "새 대화" })).toBeDisabled();
    expect(calls.some(({ method }) => method === "POST")).toBe(false);
  });

  it("removes a completed chat from both menu sections on /clear and reopens it from history", async () => {
    const user = userEvent.setup();
    const stream = eventStream();
    const others = [2, 3, 4, 5].map((i) => ({ ...feature, id: `w${i}`, branch: `test-${i}` }));
    const reply = { role: "assistant", id: "msg", content: "저장된 결과", tool_calls: [] };
    const time = "2026-12-18T00:00:00Z";
    const { calls } = renderStudio(
      <>
        <ProjectSidebar hidden={false} />
        <ReviewTargetProvider onReveal={() => {}}><AgentSidebar hidden={false} /></ReviewTargetProvider>
      </>,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [main, ...others],
          "GET /api/studio/agent/providers": providers,
          ...agentRoutes("w1", {
            "GET /agent/w1/claude/api/sessions": {
              sessions: [{ id: "s-w1", title: "시작", created_at: time, updated_at: time, message_count: 2 }],
            },
            "POST /agent/w1/claude/api/sessions/s-w1/messages": () => stream.response(),
            "GET /agent/w1/claude/api/sessions/s-w1": { id: "s-w1", messages: [reply] },
          }),
          ...Object.assign({}, ...others.map((tree) => agentRoutes(tree.id))),
        },
      },
    );
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "시작{Enter}");
    act(() => {
      stream.send({ type: "run_started", run_id: "r", session_id: "s-w1" });
      stream.send({ type: "message_completed", run_id: "r", message: reply });
      stream.send({ type: "run_completed", run_id: "r" });
    });
    expect(await screen.findByText(reply.content)).toBeVisible();
    for (const tree of others) {
      await user.click(screen.getByRole("button", { name: `${tree.branch} worktree` }));
    }
    await waitFor(() => expect(screen.queryByText(reply.content)).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "에이전트 작업 1개" }));
    await user.click(screen.getByRole("menuitem", { name: /main.*완료/ }));
    expect(await screen.findByText(reply.content)).toBeVisible();
    expect(calls.filter((call) => call.path.endsWith("/sessions/s-w1"))).toHaveLength(1);
    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "/clear{Enter}");
    expect(within(screen.getByRole("log", { name: "대화 내용" })).queryByText(reply.content)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /에이전트 작업 1개|에이전트 대화/ })).not.toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem("ssd-studio.agent.sessions")!)).toEqual({});
    expect(calls.some(({ method }) => method === "DELETE")).toBe(false);
    await user.click(screen.getByRole("button", { name: "대화 기록" }));
    const dialog = within(screen.getByRole("dialog", { name: "대화 기록" }));
    await user.click(await dialog.findByRole("button", { name: /시작.*메시지/ }));
    expect(await screen.findByText(reply.content)).toBeVisible();
  });

  it("runs two conversations in the same worktree and restores the exact conversation from history", async () => {
    const user = userEvent.setup();
    const build = eventStream();
    const question = eventStream();
    const base = "/agent/w2/claude/api/sessions";
    const approval = `${base}/build/runs/r1/approvals/p1`;
    const time = "2026-12-18T00:00:00Z";
    const ids = ["build", "question"];
    const history = [
      { id: "build", title: "빌드해 줘", created_at: time, updated_at: time, message_count: 1 },
      { id: "question", title: "질문이 있어", created_at: time, updated_at: time, message_count: 1 },
    ];
    window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w2" }));
    const routes = {
      "GET /api/studio/projects": [projectFixture()],
      "GET /api/studio/projects/p1/workspaces": [main, feature],
      "GET /api/studio/agent/providers": providers,
      ...agentRoutes("w2", {
        [`GET ${base}`]: { sessions: history },
        [`POST ${base}`]: () => ({ id: ids.shift(), created_at: time }),
        [`POST ${base}/build/messages`]: () => build.response(),
        [`POST ${base}/question/messages`]: () => question.response(),
        [`POST ${approval}`]: () => new Response(null, { status: 204 }),
        [`GET ${base}/build`]: {
          id: "build", messages: [{ id: "m1", role: "assistant", content: "저장된 빌드 기록", tool_calls: [] }],
        },
        [`GET ${base}/question`]: {
          id: "question", messages: [{ id: "m2", role: "assistant", content: "저장된 질문 기록", tool_calls: [] }],
        },
      }),
    };
    const { calls, unmount } = renderStudio(<><ProjectSidebar hidden={false} /><AgentSidebar hidden={false} /></>, { routes });
    const visibleLog = () => within(screen.getByRole("log", { name: "대화 내용" }));
    const sends = () => calls.filter((call) => call.path.endsWith("/messages"));

    await user.click(await screen.findByRole("button", { name: "Claude" }));
    const slider = screen.getByRole("slider", { name: "동시 서브에이전트 최대 개수" });
    expect(slider).toHaveValue("3");
    expect(slider).toHaveAttribute("min", "1");
    expect(slider).toHaveAttribute("max", "8");
    fireEvent.change(slider, { target: { value: "1" } });
    await user.keyboard("{Escape}");
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "빌드해 줘{Enter}");
    await waitFor(() => expect(sends()).toHaveLength(1));
    act(() => build.send({ type: "run_started", run_id: "r1", session_id: "build" }));

    await user.click(screen.getByRole("button", { name: "새 대화" }));
    expect(visibleLog().queryByText("빌드해 줘")).not.toBeInTheDocument();
    expect(sends()[0]?.signal?.aborted).toBe(false);

    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "질문이 있어{Enter}");
    await waitFor(() => expect(sends()).toMatchObject([
      { path: `${base}/build/messages`, body: { content: "빌드해 줘", client_context: { active_workspace_id: "w2", max_subagents: 1 } } },
      { path: `${base}/question/messages`, body: { content: "질문이 있어", client_context: { active_workspace_id: "w2", max_subagents: 3 } } },
    ]));
    act(() => {
      question.send({ type: "run_started", run_id: "r2", session_id: "question" });
      build.send({
        type: "tool_approval_requested", run_id: "r1", request_id: "p1", tool_name: "terminal_run", details: "make all",
      });
    });
    await screen.findByRole("button", { name: "에이전트 작업 2개 · 실행 중 1개 · 응답 대기 1개" });

    const markers = screen.getAllByRole("button", { name: /^대화 열기 · .*Claude/ });
    expect(markers).toHaveLength(2);
    expect(markers[0]?.querySelector("img")).toHaveAttribute("src", claudeIcon);
    await user.click(screen.getByRole("button", { name: /대화 열기 · .*빌드해 줘.*응답 대기/ }));
    expect(screen.getByRole("button", { name: "이번만 허용" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: /대화 열기 · .*질문이 있어.*실행 중/ }));
    expect(visibleLog().getByText("질문이 있어")).toBeVisible();
    expect(swipeConversation("right")).toBe("다음 대화");
    expect(await screen.findByRole("button", { name: "이번만 허용" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "새 대화" }));
    await user.click(screen.getByRole("button", { name: "에이전트 작업 2개 · 실행 중 1개 · 응답 대기 1개" }));
    await user.click(screen.getByRole("menuitem", { name: /빌드해 줘.*응답 대기/ }));
    expect(screen.getByRole("button", { name: "이번만 허용" })).toBeVisible();
    expect(swipeConversation("left")).toBe("이전 대화");
    expect(visibleLog().getByText("질문이 있어")).toBeVisible();
    expect(sends().every((call) => !call.signal?.aborted)).toBe(true);

    await user.click(screen.getByRole("button", { name: "대화 기록" }));
    const dialog = screen.getByRole("dialog", { name: "대화 기록" });
    await user.click(await within(dialog).findByRole("button", { name: /빌드해 줘.*메시지/ }));
    await user.click(await screen.findByRole("button", { name: "이번만 허용" }));
    expect(calls.filter((call) => call.path.includes("/approvals/"))).toMatchObject([{ path: approval }]);
    expect(sends().every((call) => !call.signal?.aborted)).toBe(true);
    expect(calls.filter((call) => call.path === `${base}/build`)).toHaveLength(0);

    act(() => {
      build.send({ type: "tool_approval_resolved", run_id: "r1", request_id: "p1", resolution: "allow" });
      build.send({ type: "run_completed", run_id: "r1" });
      question.send({
        type: "message_completed", run_id: "r2", message: { id: "m", role: "assistant", content: "질문에 대한 답", tool_calls: [] },
      });
      question.send({ type: "run_completed", run_id: "r2" });
    });
    await user.click(await screen.findByRole("button", { name: "에이전트 작업 2개" }));
    await user.click(screen.getByRole("menuitem", { name: /feature\/x.*질문이 있어.*완료/ }));
    expect(await visibleLog().findByText("질문에 대한 답")).toBeVisible();
    expect(calls.filter((call) => call.path.endsWith("/cancel"))).toHaveLength(0);

    unmount();
    renderStudio(<AgentSidebar hidden={false} />, { routes });
    expect(await screen.findByText("저장된 질문 기록")).toBeVisible();
    await user.click(await screen.findByRole("button", { name: "에이전트 대화" }));
    await user.click(await screen.findByRole("menuitem", { name: /feature\/x.*빌드해 줘/ }));
    expect(await visibleLog().findByText("저장된 빌드 기록")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Claude" }));
    expect(screen.getByRole("slider")).toHaveValue("1");
  });

  it("keeps the current history and draft instead of opening the other provider’s last conversation", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("ssd-studio.agent.sessions", JSON.stringify({ "w1/codex": "saved", "w1/claude": "other" }));
    const { calls } = renderStudio(<ReviewTargetProvider onReveal={() => {}}><AgentSidebar hidden={false} /></ReviewTargetProvider>, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": {
          ...providers, providers: [...providers.providers, { id: "codex", label: "Codex", kind: "codex", available: true }],
        },
        ...providerRoutes("w1", "codex"),
        "GET /agent/w1/codex/api/sessions/saved/run": { run: null },
        "GET /agent/w1/claude/api/sessions/other": { id: "other", messages: [] },
        "GET /agent/w1/codex/api/sessions/saved": { id: "saved", messages: [
          { id: "m1", role: "assistant", content: "이전 작업", tool_calls: [] },
        ] },
        ...agentRoutes("w1", {
          "GET /api/studio/agent/models/claude": { catalog: {
            provider: "claude", label: "Claude", auth_methods: [], efforts: [], permission_modes: [],
            defaults: { model: "haiku" },
            models: [
              { id: "haiku", label: "Haiku", available: true, efforts: [], description: "가장 빠르게 답하는 모델" },
              { id: "missing", label: "Missing", available: false, efforts: [], detail: "권한이 필요합니다" },
            ],
          } },
        }),
      },
    });
    const input = () => screen.getByRole("textbox", { name: "메시지 입력" });
    const picker = () => within(screen.getByRole("dialog", { name: "모델 설정" }));
    await waitFor(() => expect(input()).toBeEnabled());
    await user.type(input(), "첫 줄{Shift>}{Enter}{/Shift}둘째 줄");
    await user.click(screen.getByRole("button", { name: "Codex" }));
    fireEvent.change(picker().getByRole("slider"), { target: { value: "4" } });
    await user.click(picker().getByRole("tab", { name: "Claude" }));
    expect(picker().getByRole("slider")).toHaveValue("4");
    await picker().findByRole("radio", { name: "Haiku" });
    expect(picker().queryByText("가장 빠르게 답하는 모델")).toBeNull();
    expect(picker().getByRole("radio", { name: "Missing" })).toHaveAccessibleDescription("권한이 필요합니다");
    expect(input()).toHaveValue("첫 줄\n둘째 줄");
    expect(screen.getByText("이전 작업")).toBeVisible();
    await user.click(picker().getByRole("tab", { name: "Codex" }));
    expect(input()).toHaveValue("첫 줄\n둘째 줄");
    expect(screen.getByText("이전 작업")).toBeVisible();
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "에이전트 대화" }));
    await user.click(screen.getByRole("menuitem", { name: /대화 other/ }));
    expect(input()).toHaveValue("");
    await user.type(input(), "다른 질문");
    await user.click(screen.getByRole("button", { name: "에이전트 대화" }));
    await user.click(screen.getByRole("menuitem", { name: /대화 saved/ }));
    expect(input()).toHaveValue("첫 줄\n둘째 줄");
    expect(calls.some(({ path }) => path.endsWith("/messages"))).toBe(false);
  });

  it.each(["agent", "dev-agent"])("sends the follow-up to a different model on the same /%s session", async (mount) => {
    const user = userEvent.setup();
    const dev = mount === "dev-agent";
    const stream = eventStream();
    const path = `/${mount}/w1/local/api/sessions/saved/messages`;
    window.localStorage.setItem(`ssd-studio.${mount}.sessions`, JSON.stringify({ "w1/claude": "saved" }));
    const { calls } = renderStudio(<AgentSidebar hidden={false} dev={dev} />, { routes: {
      "GET /api/studio/projects": [projectFixture()],
      "GET /api/studio/projects/p1/workspaces": [main],
      "GET /api/studio/agent/providers": {
        ...providers, providers: [...providers.providers, { id: "local", label: "Local", kind: "local", available: true }],
      },
      "GET /api/studio/agent/models/claude": { catalog: null },
      "GET /api/studio/agent/models/local": runtimeFixture("local", "first", ["first", "second"]),
      [`GET /${mount}/w1/claude/api/sessions`]: { sessions: [] },
      [`GET /${mount}/w1/local/api/sessions`]: { sessions: [] },
      [`GET /${mount}/w1/claude/api/sessions/saved`]: { id: "saved", messages: [
        { id: "u", role: "user", content: "작업 시작" },
        { id: "a", role: "assistant", content: "작업 준비 완료", tool_calls: [] },
      ] },
      [`POST ${path}`]: () => stream.response(),
    } });
    const answer = await screen.findByText("작업 준비 완료");
    const input = screen.getByRole("textbox", { name: "메시지 입력" });
    await user.type(input, "이어서 진행");
    const png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
    const file = new File([Uint8Array.from(atob(png), (c) => c.charCodeAt(0))], "screen.png", { type: "image/png" });
    fireEvent.paste(input, { clipboardData: { files: [file] } });
    const image = await screen.findByAltText("첨부 이미지 1");
    await user.click(screen.getByRole("button", { name: "Claude" }));
    fireEvent.change(screen.getByRole("slider"), { target: { value: "8" } });
    await user.click(screen.getByRole("tab", { name: "Local LLM" }));
    await user.click(await screen.findByRole("radio", { name: "second" }));
    expect(screen.getByRole("slider")).toHaveValue("8");
    await user.keyboard("{Escape}");
    expect(answer).toBeVisible();
    expect(input).toHaveValue("이어서 진행");
    expect(image).toBeVisible();
    await user.click(screen.getByRole("button", { name: "보내기" }));
    await waitFor(() => expect(calls.find(call => call.path === path)?.body).toMatchObject({
      content: "이어서 진행", options: { model: "second" }, client_context: { max_subagents: 8 },
    }));
    act(() => {
      stream.send({ type: "run_started", run_id: "r", session_id: "saved" });
      stream.send({ type: "text_delta", run_id: "r", text: "작업 끝" });
      stream.send({ type: "run_completed", run_id: "r" });
      stream.close();
    });
    expect(await screen.findByText("작업 끝")).toBeVisible();
    expect(screen.getByText("작업 시작", { selector: "article" })).toBeVisible();
    expect(calls.some(call => call.method === "POST" && call.path.endsWith("/sessions"))).toBe(false);
    expect(Object.values(JSON.parse(window.localStorage.getItem(`ssd-studio.${mount}.sessions`)!))).toEqual(["saved"]);
  });

  it("restores a Claude plan and its unsent draft after other conversations evict its panel", async () => {
    const user = userEvent.setup();
    const time = "2026-12-18T00:00:00Z";
    const history = [1, 2, 3, 4].map((i) => ({
      id: `s${i}`, title: `이전 대화 ${i}`, created_at: time, updated_at: time, message_count: 1,
    }));
    renderStudio(
      <ReviewTargetProvider onReveal={() => {}}><AgentSidebar hidden={false} /></ReviewTargetProvider>,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [main],
          "GET /api/studio/agent/providers": providers,
          ...agentRoutes("w1", {
            "GET /api/studio/agent/models/claude": { catalog: {
              provider: "claude", label: "Claude", auth_methods: [], efforts: [],
              models: [{ id: "claude-haiku-5-5", label: "Haiku", available: true, efforts: [] }],
              permission_modes: [
                { id: "bypassPermissions", label: "로컬 전체 권한", available: true },
                { id: "plan", label: "플랜", available: true },
              ],
              defaults: { model: "claude-haiku-5-5", permission_mode: "bypassPermissions" },
            } },
            "GET /agent/w1/claude/api/sessions": { sessions: history },
            ...Object.fromEntries(history.map(({ id, title }) => [`GET /agent/w1/claude/api/sessions/${id}`, {
              id, messages: [{ id, role: "user", content: title }],
            }])),
          }),
        },
      },
    );
    const input = () => screen.getByRole("textbox", { name: "메시지 입력" });
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "아직 보내지 않은 질문");
    const openPlanChoice = async () => {
      await user.click(await screen.findByRole("button", { name: /Haiku/ }));
      const picker = within(await screen.findByRole("dialog", { name: "모델 설정" }));
      await user.click(picker.getByText("권한", { selector: "summary span" }));
      return picker.getByRole("radio", { name: "플랜" });
    };
    await user.click(await openPlanChoice());
    fireEvent.change(screen.getByRole("slider"), { target: { value: "1" } });
    await user.keyboard("{Escape}");
    const original = input();
    for (const { title } of history) {
      await user.click(screen.getByRole("button", { name: "대화 기록" }));
      const dialog = within(screen.getByRole("dialog", { name: "대화 기록" }));
      await user.click(await dialog.findByRole("button", { name: new RegExp(`${title}.*메시지`) }));
      const log = within(screen.getByRole("log", { name: "대화 내용" }));
      expect(await log.findByText(title)).toBeVisible();
    }
    expect(await openPlanChoice()).not.toBeChecked();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(original).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "에이전트 대화" }));
    await user.click(screen.getByRole("menuitem", { name: /main.*새 대화/ }));
    expect(input()).toHaveValue("아직 보내지 않은 질문");
    expect(await openPlanChoice()).toBeChecked();
    expect(screen.getByRole("slider")).toHaveValue("1");
  });

  it("keeps deleted drafts and unused blank conversations out of the work menu", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/claude/api/sessions";
    const time = "2026-12-18T00:00:00Z";
    const history = [
      { id: "keep", title: "보관할 대화", created_at: time, updated_at: time, message_count: 1 },
      { id: "remove", title: "삭제할 대화", created_at: time, updated_at: time, message_count: 1 },
    ];
    const stale = { sessions: [...history] };
    let holdList = false;
    let finishList!: () => void;
    window.localStorage.setItem("ssd-studio.agent.sessions", JSON.stringify({ "w1/claude": "keep", "w1/claude/old-blank": "" }));
    renderStudio(<ReviewTargetProvider onReveal={() => {}}><AgentSidebar hidden={false} /></ReviewTargetProvider>, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": providers,
        ...agentRoutes("w1", {
          [`GET ${base}`]: () => holdList
            ? new Promise((resolve) => { finishList = () => resolve(stale); })
            : { sessions: history },
          [`DELETE ${base}/remove`]: () => {
            history.pop();
            return new Response(null, { status: 204 });
          },
          ...Object.fromEntries(history.map(({ id, title }) => [`GET ${base}/${id}`, {
            id, messages: [{ id, role: "user", content: title }],
          }])),
        }),
      },
    });
    const openHistory = async () => {
      await user.click(await screen.findByRole("button", { name: "대화 기록" }));
      return within(screen.getByRole("dialog", { name: "대화 기록" }));
    };
    const openSession = async (title: string) => {
      const dialog = await openHistory();
      await user.click(await dialog.findByRole("button", { name: new RegExp(`${title}.*메시지`) }));
      expect(await within(screen.getByRole("log")).findByText(title)).toBeVisible();
    };

    await openSession("삭제할 대화");
    await user.type(screen.getByRole("textbox", { name: "메시지 입력" }), "삭제할 초안");
    await openSession("보관할 대화");
    holdList = true;
    await user.click(screen.getByRole("button", { name: "새 대화" }));
    expect(Object.values(JSON.parse(window.localStorage.getItem("ssd-studio.agent.sessions")!))).toEqual(["remove"]);
    holdList = false;
    expect(swipeConversation("left")).toBe("이전 대화");
    expect(await within(screen.getByRole("log")).findByText("보관할 대화")).toBeVisible();

    const dialog = await openHistory();
    await user.click(await dialog.findByRole("button", { name: "삭제할 대화 삭제" }));
    await user.click(within(dialog.getByRole("group", { name: "삭제할 대화 삭제" })).getByRole("button", { name: "삭제" }));
    await waitFor(() => expect(dialog.queryByRole("button", { name: /삭제할 대화.*메시지/ })).not.toBeInTheDocument());
    await user.click(dialog.getByRole("button", { name: "닫기" }));
    await act(async () => finishList());
    expect(swipeConversation("left")).toBeUndefined();

    await user.click(screen.getByRole("button", { name: "에이전트 대화" }));
    const menu = within(screen.getByRole("menu"));
    expect(menu.queryByRole("menuitem", { name: /새 대화/ })).not.toBeInTheDocument();
    expect(menu.getAllByRole("menuitem", { name: /보관할 대화/ })).toHaveLength(1);
  });

  it.each(["실패", "완료", "취소"])("settles a dropped Codex run as %s even if history fails", async (outcome) => {
    const user = userEvent.setup();
    const stream = eventStream();
    const path = "/agent/w1/codex/api/sessions/s-w1";
    const { calls } = renderStudio(<AgentSidebar hidden={false} />, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": {
          ...providers, providers: [{ id: "codex", label: "Codex", kind: "codex", available: true }],
        },
        ...agentRoutes("w1", {
          "GET /api/studio/agent/models/codex": runtimeFixture("codex", "test-model"),
          [`POST ${path}/messages`]: () => stream.response(),
          [`GET ${path}`]: () => jsonResponse({ error: { code: "unavailable", message: "기록 조회 실패" } }, 503),
          [`GET ${path}/runs/r1/events`]: () => outcome === "취소"
            ? new Response("", { status: 503 })
            : jsonResponse({ error: { code: "run_not_found", message: "실행 없음" } }, 404),
          [`POST ${path}/runs/r1/cancel`]: { cancelled: true },
          [`GET ${path}/run`]: () => ({
            run: {
              client_request_id: (calls.find((call) => call.path === `${path}/messages`)!.body as { client_request_id: string }).client_request_id,
              run_id: "r1", status: "finished", terminal: { type: "run_completed", run_id: "r1" },
            },
          }),
        }, "codex"),
      },
    });
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "작업 시작{Enter}");
    await waitFor(() => expect(calls.some((call) => call.path === `${path}/messages`)).toBe(true));
    act(() => {
      if (outcome !== "완료") stream.send({ type: "run_started", run_id: "r1", session_id: "s-w1", seq: 1 });
      stream.close();
    });
    if (outcome === "취소") {
      await screen.findByText(/연결이 끊겨 다시 연결하는 중/);
      await user.click(screen.getByRole("button", { name: "중지" }));
    }
    await waitFor(() => expect(calls.some((call) => call.path === path)).toBe(true));
    await user.click(await screen.findByRole("button", { name: "에이전트 작업 1개" }));
    await user.click(screen.getByRole("menuitem", { name: new RegExp(`Codex.*${outcome}`) }));
    await user.click(screen.getByRole("button", { name: "새 대화" }));
    expect(screen.queryByRole("button", { name: /에이전트 작업 1개|에이전트 대화/ })).not.toBeInTheDocument();
  });

  it("restores concurrent Codex conversations in the same tab without selecting background panels", async () => {
    const user = userEvent.setup();
    // Exceed the idle panel cache limit while restoring all six at once.
    const streams = Array.from({ length: 6 }, () => eventStream());
    const base = "/agent/w1/codex/api/sessions";
    const ids = streams.map((_, index) => `s${index + 1}`);
    const routes = {
      "GET /api/studio/projects": [projectFixture()],
      "GET /api/studio/projects/p1/workspaces": [main],
      "GET /api/studio/agent/providers": {
        ...providers, providers: [{ id: "codex", label: "Codex", kind: "codex", available: true }],
      },
      ...agentRoutes("w1", {
        "GET /api/studio/agent/models/codex": runtimeFixture("codex", "test-model"),
        [`POST ${base}`]: () => ({ id: ids.shift() }),
        ...Object.fromEntries(streams.map((stream, index) => [
          `POST ${base}/s${index + 1}/messages`, () => stream.response(),
        ])),
      }, "codex"),
    };
    const view = <><ProjectSidebar hidden={false} /><AgentSidebar hidden={false} /></>;
    const first = renderStudio(view, { routes });
    for (const [i, stream] of streams.entries()) {
      if (i) await user.click(screen.getByRole("button", { name: "새 대화" }));
      await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), `job${i}{Enter}`);
      await screen.findByRole("button", { name: new RegExp(`대화 열기 · .*job${i}`) });
      act(() => stream.send({ type: "run_started", run_id: "r", session_id: `s${i + 1}`, seq: 1 }));
    }
    first.unmount();
    const resumed = (id: string) => ({
      [`GET ${base}/${id}`]: { id, messages: [] },
      [`GET ${base}/${id}/run`]: { run: {
        session_id: id, run_id: "r", status: "running", reconnectable: true, kind: "message",
        turn_id: "turn", user_message: `작업 ${id}`, first_seq: 1, last_seq: 1, pending_approvals: [], pending_inputs: [],
      } },
      [`GET ${base}/${id}/runs/r/events`]: () => eventStream().response(),
    });
    const running = streams.flatMap((_, index) => Object.entries(resumed(`s${index + 1}`)));
    const { calls } = renderStudio(view, { routes: { ...routes, ...Object.fromEntries(running) } });
    const one = await screen.findByRole("button", { name: /대화 열기 · .*작업 s1/ });
    await waitFor(() => expect(screen.getAllByRole("button", { name: /대화 열기 · .*작업 s/ })).toHaveLength(6));
    expect(within(screen.getByRole("log")).getByText("작업 s6")).toBeVisible();
    await user.click(one);
    expect(within(screen.getByRole("log")).getByText("작업 s1")).toBeVisible();
    expect(calls.filter((call) => call.path.endsWith("/run"))).toHaveLength(6);
    expect(calls.some((call) => call.method === "POST")).toBe(false);
  });

  describe("restored Codex activity", () => {
    const path = "/agent/w1/codex/api/sessions/s1";
    const approval = {
      type: "tool_approval_requested", run_id: "r1", request_id: "a", tool_name: "terminal_run", details: "make",
    };
    const question = {
      type: "user_input_requested", run_id: "r1", request_id: "q", call_id: "c", tool_name: "AskUserQuestion",
      request: { kind: "ask_user_question", questions: [{
        header: "대상", question: "빌드 대상은?", options: [{ label: "debug" }, { label: "release" }], multiSelect: false,
      }] }, expires_at: null,
    };
    function TargetControls() {
      const { setPcTargets } = usePcTargets("w1");
      return <>
        <button onClick={() => setPcTargets([])}>선택 해제</button>
        <button onClick={() => setPcTargets([{ id: "ssh:a", version: "old" }])}>이전 접속 설정</button>
      </>;
    }
    function restore(snapshot: Record<string, unknown>, events: () => Response) {
      window.localStorage.setItem("ssd-studio.agent.sessions", JSON.stringify({ "w1/codex": "s1" }));
      return renderStudio(<><TargetControls /><AgentSidebar hidden={false} /></>, {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [main],
          "GET /api/studio/agent/providers": {
            ...providers, providers: [{ id: "codex", label: "Codex", kind: "codex", available: true }],
          },
          ...agentRoutes("w1", {
            "GET /api/studio/agent/models/codex": runtimeFixture("codex", "test-model"),
            [`GET ${path}`]: { id: "s1", messages: [] },
            [`GET ${path}/run`]: { run: {
              session_id: "s1", run_id: "r1", status: "running", reconnectable: true, kind: "message",
              turn_id: "turn", user_message: "빌드", first_seq: 1, last_seq: 1, pending_approvals: [], pending_inputs: [],
              ...snapshot,
            } },
            [`GET ${path}/runs/r1/events`]: events,
          }, "codex"),
        },
      });
    }
    const badge = (name: string) => screen.findByRole("button", { name: `에이전트 작업 1개 · ${name} 1개` });

    it("retains a pending approval outside the reconnect replay window", async () => {
      const first = eventStream();
      const second = eventStream();
      let attempts = 0;
      restore({}, () => (++attempts === 1 ? first : second).response());
      await badge("실행 중");
      act(() => {
        first.send({ type: "run_started", run_id: "r1", session_id: "s1", seq: 1 });
        first.send({ ...approval, seq: 2 });
        first.send({ type: "text_delta", run_id: "r1", text: "진행", seq: 3 });
      });
      await badge("응답 대기");
      act(() => first.close());
      await waitFor(() => expect(attempts).toBe(2));
      act(() => second.send({ type: "text_delta", run_id: "r1", text: "계속", seq: 4 }));
      await screen.findByText(/진행계속/);
      await badge("응답 대기");
      act(() => second.send({ type: "tool_approval_resolved", run_id: "r1", request_id: "a", resolution: "allow", seq: 5 }));
      await badge("실행 중");
    });

    it("uses all pending requests from a snapshot after an event gap", async () => {
      const stream = eventStream();
      restore({ first_seq: 3, last_seq: 5, pending_approvals: [approval], pending_inputs: [question] }, stream.response);
      await badge("응답 대기");
      act(() => stream.send({ type: "tool_approval_resolved", run_id: "r1", request_id: "a", resolution: "allow", seq: 6 }));
      await screen.findByText("빌드 대상은?");
      await badge("응답 대기");
      act(() => stream.send({ type: "user_input_resolved", run_id: "r1", request_id: "q", resolution: "answered", seq: 7 }));
      await badge("실행 중");
    });

    it.each(["선택 해제", "이전 접속 설정"])("releases a failed restored run with a blocked composer (%s)", async (choice) => {
      const user = userEvent.setup();
      const first = eventStream();
      let attempts = 0;
      restore({}, () => ++attempts === 1 ? first.response()
        : jsonResponse({ error: { code: "not_available", message: "실행 복구 실패" } }, 403));
      await badge("실행 중");
      await user.click(screen.getByRole("button", { name: choice }));
      await screen.findByText(/선택한 PC .*재선택 필요/);
      act(() => first.close());
      await waitFor(() => expect(attempts).toBe(2));
      await user.click(await screen.findByRole("button", { name: "에이전트 작업 1개" }));
      await user.click(screen.getByRole("menuitem", { name: /Codex.*실패/ }));
      await user.click(screen.getByRole("button", { name: "새 대화" }));
      expect(screen.queryByRole("button", { name: /에이전트 작업 1개|에이전트 대화/ })).not.toBeInTheDocument();
    });
  });

  it("keeps a hidden Codex run reconnecting above the panel cache limit", async () => {
    const user = userEvent.setup();
    const streams = Array.from({ length: 4 }, () => eventStream());
    const base = "/agent/w1/codex/api/sessions";
    let created = 0;
    const { calls } = renderStudio(<AgentSidebar hidden={false} />, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": {
          ...providers, providers: [{ id: "codex", label: "Codex", kind: "codex", available: true }],
        },
        ...agentRoutes("w1", {
          "GET /api/studio/agent/models/codex": runtimeFixture("codex", "test-model"),
          [`POST ${base}`]: () => ({ id: `s${created++}` }),
          ...Object.fromEntries(streams.map((stream, i) => [`POST ${base}/s${i}/messages`, () => stream.response()])),
          [`GET ${base}/s0/run`]: () => new Promise(() => {}),
        }, "codex"),
      },
    });
    for (let i = 0; i < streams.length; i++) {
      await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "작업{Enter}");
      await waitFor(() => expect(calls.some((call) => call.path === `${base}/s${i}/messages`)).toBe(true));
      await user.click(screen.getByRole("button", { name: "새 대화" }));
    }
    act(() => streams[0]!.close());
    await waitFor(() => expect(calls.find((call) => call.path === `${base}/s0/run`)?.signal?.aborted).toBe(false));
    expect(screen.getByText(/연결이 끊겨 다시 연결하는 중/)).not.toBeVisible();
  });

  it.each(["restore", "reconnect", "expired replay"])("keeps a Codex run when opening a new chat during %s", async (phase) => {
    const user = userEvent.setup();
    if (phase !== "reconnect") {
      window.localStorage.setItem("ssd-studio.agent.sessions", JSON.stringify({ "w1/codex": "s-w1" }));
    }
    const stream = eventStream();
    const resumed = eventStream();
    const path = "/agent/w1/codex/api/sessions/s-w1";
    let resolveLookup!: (result: unknown) => void;
    let lookups = 0;
    const { calls } = renderStudio(<AgentSidebar hidden={false} />, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": {
          ...providers, providers: [{ id: "codex", label: "Codex", kind: "codex", available: true }],
        },
        ...agentRoutes("w1", {
          "GET /api/studio/agent/models/codex": runtimeFixture("codex", "test-model"),
          [`GET ${path}`]: { id: "s-w1", messages: [] },
          [`POST ${path}/messages`]: () => stream.response(),
          [`GET ${path}/run`]: () => ++lookups === 1
            ? new Promise((resolve) => { resolveLookup = resolve; })
            : { run: {
              run_id: "r1", status: "finished", terminal: { type: "run_completed", run_id: "r1" },
              first_seq: 2, last_seq: 3, pending_approvals: [], pending_inputs: [],
            } },
          [`GET ${path}/runs/r1/events`]: () => phase === "expired replay"
            ? jsonResponse({ error: { code: "run_events_expired", message: "이벤트 만료" } }, 410)
            : resumed.response(),
        }, "codex"),
      },
    });
    let clientRequestId: string | undefined;
    if (phase === "reconnect") {
      await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "작업 시작{Enter}");
      const request = () => calls.find((call) => call.path === `${path}/messages`);
      await waitFor(() => expect(request()).toBeDefined());
      clientRequestId = (request()!.body as { client_request_id: string }).client_request_id;
      act(() => stream.close());
      await screen.findByText(/연결이 끊겨 다시 연결하는 중/);
    }
    await waitFor(() => expect(resolveLookup).toBeDefined());
    await user.click(screen.getByRole("button", { name: "새 대화" }));
    expect(calls.find((call) => call.path === `${path}/run`)?.signal?.aborted).toBe(false);
    await act(async () => resolveLookup({ run: {
      client_request_id: clientRequestId, run_id: "r1", status: "running", reconnectable: true, first_seq: 1,
      kind: "message", turn_id: "turn", user_message: "작업 시작", pending_approvals: [], pending_inputs: [],
    } }));
    if (phase === "expired replay") {
      await waitFor(() => expect(lookups).toBe(2));
    } else {
      await screen.findByRole("button", { name: /에이전트 작업 1개 · 실행 중/ });
      act(() => {
        resumed.send({ type: "run_started", run_id: "r1", session_id: "s-w1", seq: 1 });
        resumed.send({ type: "run_completed", run_id: "r1", seq: 2 });
      });
    }
    await user.click(await screen.findByRole("button", { name: "에이전트 작업 1개" }));
    await user.click(screen.getByRole("menuitem", { name: /Codex.*완료/ }));
    await user.click(screen.getByRole("button", { name: "새 대화" }));
    expect(screen.queryByRole("button", { name: /에이전트 작업 1개|에이전트 대화/ })).not.toBeInTheDocument();
  });

  it.each([
    ["run_failed", "실패"],
    ["run_cancelled", "취소"],
    ["disconnected", "실패"],
  ])("does not report %s as success", async (end, label) => {
    const user = userEvent.setup();
    const stream = eventStream();
    renderStudio(<AgentSidebar hidden={false} />, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": providers,
        ...agentRoutes("w1", { "POST /agent/w1/claude/api/sessions/s-w1/messages": () => stream.response() }),
      },
    });
    await user.type(await screen.findByRole("textbox", { name: "메시지 입력" }), "시작{Enter}");
    await screen.findByRole("button", { name: /에이전트 작업 1개 · 실행 중/ });
    act(() => {
      stream.send({ type: "run_started", run_id: "ra", session_id: "s-w1" });
      if (end !== "disconnected") stream.send({ type: end, run_id: "ra", error: { code: "run_timeout", message: "Timed out" } });
      stream.close();
    });
    await user.click(await screen.findByRole("button", { name: "에이전트 작업 1개" }));
    const task = screen.getByRole("menuitem", { name: /firmware · main/ });
    expect(task).toHaveTextContent(`Claude · ${label}`);
    expect(task).not.toHaveTextContent("완료");
  });

  it.each([
    ["dev-agent", "claude", "claude"],
    ["agent", "claude", "claude"],
    ["dev-agent", "codex", "codex_delegation"],
    ["agent", "codex", "codex_delegation"],
    ["dev-agent", "local", "delegation"],
    ["agent", "local", "delegation"],
  ] as const)("queues input on /%s during a %s review until the parent finishes", async (mount, kind, source) => {
    const user = userEvent.setup();
    const review = eventStream();
    const followup = eventStream();
    const base = `/${mount}/w1/${kind}/api`;
    const path = `${base}/sessions/parent/messages`;
    let sends = 0;
    const { calls } = renderStudio(
      <ReviewTargetProvider onReveal={() => {}}><AgentSidebar hidden={false} dev={mount === "dev-agent"} /></ReviewTargetProvider>,
      {
        routes: {
          "GET /api/studio/projects": [projectFixture()],
          "GET /api/studio/projects/p1/workspaces": [main],
          "GET /api/studio/agent/providers": {
            ...providers, providers: [{ id: kind, label: kind, kind, available: true }],
          },
          [`GET /api/studio/agent/models/${kind}`]: { ...runtimeFixture(kind, "test-model"), steering: true },
          [`GET ${base}/sessions`]: { sessions: [] },
          [`POST ${base}/sessions`]: { id: "parent", created_at: "2026-12-18T00:00:00Z" },
          [`POST ${path}`]: () => (++sends === 1 ? review : followup).response(),
        },
      },
    );
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    await user.type(composer, "변경분 검토{Enter}");
    await waitFor(() => expect(sends).toBe(1));
    const child = { source, id: "child", label: "변경분 리뷰", status: "running" };
    act(() => {
      review.send({ type: "run_started", run_id: "r1", session_id: "parent" });
      review.send({ type: "subagent_updated", run_id: "r1", subagent: child });
    });
    const group = await screen.findByText("맡기기");
    await user.type(composer, "검토 결과 요약{Enter}");
    expect(screen.getByRole("button", { name: "1번 예약 취소" })).toBeEnabled();
    expect(within(group.closest("summary")!).getByRole("img", { name: "실행 중" })).toBeVisible();
    expect(group.closest(".alc-turn")).toHaveTextContent("변경분 검토");
    expect(review.state.cancelled).toBe(false);
    expect(calls.some(({ path }) => /\/(cancel|steer)$/.test(path))).toBe(false);
    act(() => {
      review.send({ type: "subagent_updated", run_id: "r1", subagent: { ...child, status: "completed" } });
      review.send({ type: "text_delta", run_id: "r1", text: "검토를 마쳤습니다" });
    });
    await screen.findByText("검토를 마쳤습니다");
    expect(sends).toBe(1);
    act(() => review.send({ type: "run_completed", run_id: "r1" }));
    await waitFor(() => expect(sends).toBe(2));
    expect(calls.filter((call) => call.path === path)[1]?.body).toMatchObject({ content: "검토 결과 요약" });
    act(() => {
      followup.send({ type: "run_started", run_id: "r2", session_id: "parent" });
      followup.send({ type: "text_delta", run_id: "r2", text: "수정할 사항이 없습니다" });
      followup.send({ type: "run_completed", run_id: "r2" });
    });
    expect(await screen.findByText("수정할 사항이 없습니다")).toBeVisible();
    expect(sends).toBe(2);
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
    const marker = screen.getByRole("button", { name: /대화 열기 · .*main.*빌드해 줘.*실행 중/ });
    expect(marker).toBeVisible();
    expect(screen.getByRole("button", { name: "에이전트 작업 1개 · 실행 중 1개" })).toBeInTheDocument();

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
    await waitFor(() => expect(marker).toHaveAccessibleName(/응답 대기/));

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
    await user.click(screen.getByRole("button", { name: "에이전트 작업 1개 · 응답 대기 1개" }));
    await user.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: /main/ }));
    expect(await screen.findByRole("button", { name: "이번만 허용" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "중지" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "에이전트 작업 1개 · 응답 대기 1개" })).toBeInTheDocument();

    // The run ends: the markers go.
    act(() => {
      stream.send({ type: "tool_approval_resolved", run_id: "r1", request_id: "a1", resolution: "allow" });
      stream.send({ type: "run_completed", run_id: "r1", usage: { input_tokens: 1, output_tokens: 1 } });
    });
    await waitFor(() => expect(marker).not.toBeInTheDocument());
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

    // An active run keeps its client and controls until completion.
    await user.click(within(dialog).getByRole("tab", { name: "Local LLM" }));
    expect(within(dialog).getByRole("radio", { name: "Qwen 로컬" })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("button", { name: "중지" })).toBeVisible();
    expect(stream.state.cancelled).toBe(false);
    act(() => {
      stream.send({ type: "text_delta", run_id: "r1", text: "빌드 완료" });
      stream.send({ type: "run_completed", run_id: "r1" });
      stream.close();
    });
    await screen.findByText("빌드 완료");
    await user.click(within(dialog).getByRole("tab", { name: "Claude" }));
    // The Local LLM tab switches to its first available one in the same conversation.
    await user.click(within(dialog).getByRole("tab", { name: "Local LLM" }));
    dialog = await screen.findByRole("dialog", { name: "모델 설정" });
    expect(screen.getByRole("button", { name: "Qwen 로컬" })).toHaveAttribute("aria-expanded", "true");
    expect(within(dialog).getByRole("tab", { name: "Local LLM" })).toHaveFocus();
    expect(document.querySelectorAll('[role="dialog"]')).toHaveLength(1);
    expect(document.querySelectorAll(".ss-agent__panel")).toHaveLength(1);
    expect(screen.getByText("빌드 완료")).toBeVisible();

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

    // Back to Claude, then Local LLM again: the last one used.
    await user.click(within(dialog).getByRole("tab", { name: "Claude" }));
    dialog = await screen.findByRole("dialog", { name: "모델 설정" });
    expect(screen.getByText("빌드 완료")).toBeVisible();
    expect(within(dialog).getByRole("tab", { name: "Claude" })).toHaveFocus();
    await user.click(within(dialog).getByRole("tab", { name: "Local LLM" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Gemma" })).toHaveAttribute("aria-expanded", "true"));

    // Escape closes it, focus back on the chip.
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Gemma" })).toHaveFocus();

    // Removing the previous provider leaves this conversation alone.
    await user.click(screen.getByRole("button", { name: "Gemma" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("radio", { name: "Qwen 로컬" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Qwen 로컬" })).toHaveAttribute("aria-expanded", "true"));
    expect(within(screen.getByRole("dialog")).getByRole("radio", { name: "Qwen 로컬" })).toHaveFocus();
    expect(document.querySelectorAll(".ss-agent__panel")).toHaveLength(1);
    catalog = { ...catalog, providers: catalog.providers.filter((provider) => provider.id !== "gemma") };
    await user.click(screen.getByRole("button", { name: "reload providers" }));
    await waitFor(() => expect(document.querySelectorAll(".ss-agent__panel")).toHaveLength(1));
    expect(screen.getByText("빌드 완료")).toBeVisible();
  });

  it.each([false, true])("reloads the local catalog in an open session (old default retained: %s)", async (keepOld) => {
    const user = userEvent.setup();
    const base = "/agent/w1/local/api";
    const key = "ssd-studio.run-options.local";
    const stream = eventStream();
    window.localStorage.setItem("ssd-studio.agent.sessions", JSON.stringify({ "w1/local": "saved" }));
    window.localStorage.setItem(key, JSON.stringify({ model: "old", thinking: true, permission_mode: "plan" }));
    let changed = false;
    const { calls } = renderStudio(<><AgentSidebar hidden={false} /><ReloadProviders /></>, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": {
          providers: [{ kind: "local", id: "local", label: "Lab", available: true }],
        },
        ...agentRoutes("w1", {
          "GET /api/studio/agent/models/local": () => jsonResponse({ catalog: {
            provider: "local", auth_methods: [], efforts: [],
            model_discovery: [{ endpoint: "lab", stale: false, error: null }],
            permission_modes: [{ id: "plan", label: "계획", available: true }],
            models: (changed ? ["new", "other", ...(keepOld ? ["old"] : [])] : ["old"]).map((id) => ({
              id, label: id, available: true, efforts: [], thinking: false,
            })),
            defaults: { model: changed ? "new" : "old" },
          } }),
          [`GET ${base}/sessions/saved`]: { id: "saved", messages: [{ role: "user", id: "msg", content: "이전 대화" }] },
          [`POST ${base}/sessions/saved/messages`]: () => stream.response(),
        }, "local"),
      },
    });
    await screen.findByRole("button", { name: /Lab · old/ });
    await within(screen.getByRole("log", { name: "대화 내용" })).findByText("이전 대화");
    const input = screen.getByRole("textbox", { name: "메시지 입력" });
    await user.type(input, "초안");
    changed = true;
    await user.click(screen.getByRole("button", { name: "reload providers" }));
    const chip = await screen.findByRole("button", { name: "Lab · new · 계획" });
    expect(input).toHaveValue("초안");
    expect(screen.queryByRole("radio", { name: "계획" })).not.toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem(key)!)).toEqual({ permission_mode: "plan" });
    await user.click(chip);
    const picker = within(screen.getByRole("dialog", { name: "모델 설정" }));
    await user.click(picker.getByText("권한", { selector: "summary span" }));
    expect(picker.getByRole("radio", { name: "계획" })).toBeChecked();
    expect(!!picker.queryByRole("radio", { name: "old" })).toBe(keepOld);
    await user.click(picker.getByRole("radio", { name: "other" }));
    await user.keyboard("{Escape}");
    await user.click(input);
    await user.keyboard("{Enter}");
    await waitFor(() => expect(calls.find((call) => call.path === `${base}/sessions/saved/messages`)?.body)
      .toMatchObject({ content: "초안", options: { model: "other", permission_mode: "plan" } }));
    act(() => stream.send({ type: "run_started", run_id: "run", session_id: "saved" }));
    await screen.findByRole("button", { name: "중지" });
    changed = false;
    await user.click(screen.getByRole("button", { name: "reload providers" }));
    expect(screen.getByRole("button", { name: "Lab · other · 계획" })).toBeVisible();
    expect(stream.state.cancelled).toBe(false);
    await user.click(screen.getByRole("button", { name: "새 대화" }));
    expect(await screen.findByRole("button", { name: "Lab · other · 계획" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Lab · other · 계획" }));
    expect(screen.getByRole("radio", { name: "other" })).toBeChecked();
    await user.keyboard("{Escape}");
    act(() => {
      stream.send({ type: "run_completed", run_id: "run" });
      stream.close();
    });
    expect(await screen.findByRole("button", { name: "Lab · old · 계획" })).toBeVisible();
  });

  it("loads models once and refreshes from settings without replacing history or the draft", async () => {
    const user = userEvent.setup();
    const base = "/agent/w1/local/api";
    const session = `${base}/sessions/kept`;
    window.localStorage.setItem("ssd-studio.agent.sessions", JSON.stringify({ "w1/local": "kept" }));
    const status = { endpoint: "lab", stale: false, error: null };
    const model = (id: string) => ({ id, label: id, available: true, efforts: [] });
    const info = (models: ReturnType<typeof model>[]) => ({
      catalog: { provider: "local", label: "Lab", auth_methods: [], permission_modes: [], efforts: [],
        defaults: { model: "first" }, model_discovery: [status], models }, models: [],
    });
    function Panel() {
      const [opened, open] = useState(false);
      return <>
        <AgentSidebar hidden={false} />
        <button onClick={() => open(true)}>Settings</button>
        {opened && <SettingsDialog initialTarget="models" onClose={() => open(false)} />}
      </>;
    }
    const { calls } = renderStudio(<Panel />, {
      routes: {
        "GET /api/studio/projects": [projectFixture()],
        "GET /api/studio/projects/p1/workspaces": [main],
        "GET /api/studio/agent/providers": {
          providers: [{ kind: "local", id: "local", label: "Lab", available: true }],
        },
        ...agentRoutes("w1", {
          "GET /api/studio/agent/models/local": info([model("first")]),
          "POST /api/studio/agent/models/local": info([model("first"), model("next")]),
          [`GET ${session}`]: { id: "kept", messages: [
            { role: "user", id: "u", content: "기존 질문" },
            { role: "assistant", id: "a", content: "기존 답변", tool_calls: [] },
          ] },
        }, "local"),
      },
    });
    const log = within(await screen.findByRole("log", { name: "대화 내용" }));
    await log.findByText("기존 답변");
    const input = screen.getByRole("textbox", { name: "메시지 입력" });
    await user.type(input, "후속 질문");
    await user.click(await screen.findByRole("button", { name: "Lab · first" }));
    const dialog = within(screen.getByRole("dialog", { name: "모델 설정" }));
    expect(dialog.queryByRole("radio", { name: "next" })).toBeNull();
    fireEvent.focus(window);
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "Settings" }));
    expect(calls.filter((call) => call.path.endsWith("/models/local"))).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "새로고침" }));
    await screen.findByText("next");
    await user.keyboard("{Escape}");
    await user.click(await screen.findByRole("button", { name: "Lab · first" }));
    const updated = within(screen.getByRole("dialog", { name: "모델 설정" }));
    await user.click(await updated.findByRole("radio", { name: "next" }));
    await user.click(updated.getByRole("button", { name: "닫기" }));
    expect(calls.filter((call) => call.path.endsWith("/models/local")).map((call) => call.method)).toEqual(["GET", "POST"]);
    expect(screen.getByRole("button", { name: "Lab · next" })).toHaveFocus();
    expect(log.getByText("기존 질문")).toBeVisible();
    expect(log.getByText("기존 답변")).toBeVisible();
    expect(input).toHaveValue("후속 질문");
    expect(calls.filter((call) => call.path === session)).toHaveLength(1);
    expect(calls.some((call) => call.method === "POST" && call.path === `${base}/sessions`)).toBe(false);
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

    // Choosing Gemma still switches; the draft stays on the same panel.
    await user.click(within(screen.getByRole("dialog")).getByRole("radio", { name: "Gemma" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Gemma" })).toHaveAttribute("aria-expanded", "true"));
    expect(document.querySelectorAll(".ss-agent__panel")).toHaveLength(1);
    expect(screen.getByRole("textbox", { name: "메시지 입력" })).toHaveValue("초안");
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
    expect(within(dialog).getByRole("tabpanel")).toHaveTextContent("등록된 Local LLM 없음");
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
    [`GET /api/studio/agent/models/${providerId}`]: { catalog: null },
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
    { status: awaitingUser ? "awaiting_user" : "running", projectId: "p1", workspaceId: "w1",
      provider: provider(providerId, providerId === "claude" ? "claude" : "local") },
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
        workspace: { projectId: "p1", id: "w1", activity: new Map([
          ["p2:w1/local-b", { status: "running", projectId: "p2", workspaceId: "w1", provider: provider("local-b", "local") }],
          busy("claude", false),
          ["w1/local-a/first", busy("local-a", false)[1]],
          busy("local-a", true),
          ["w1/local-a/last", busy("local-a", false)[1]],
          ["w2/local-b", { status: "running", projectId: "p1", workspaceId: "w2", provider: provider("local-b", "local") }],
          ["w1/local-b", { status: "completed", projectId: "p1", workspaceId: "w1", provider: provider("local-b", "local") }],
        ]) },
        preferredByKind: { local: "local-a" },
        onManageLocal,
      },
    );

    expect(groups.map((group) => group.label)).toEqual(["Codex", "Claude", "Local LLM", "OpenAI 호환"]);
    expect(groups.map((group) => group.providers.map((item) => item.id))).toEqual([
      ["codex"],
      ["claude"],
      ["local-b", "local-a"],
      ["oa"],
    ]);
    const [, claude, local, openai] = groups;
    expect(claude?.providers[0]?.activity).toBe("running");
    expect(local?.providers.map((item) => item.activity)).toEqual([null, "awaiting_user"]); // another workspace's run is not this one's
    expect(local?.preferred).toBe("local-a");
    expect(local?.manage).toEqual({ label: "Local LLM 관리", onSelect: onManageLocal });
    expect(openai?.providers[0]).toMatchObject({ available: false, detail: "API 키 없음" });
    expect(openai?.manage).toBeNull();
  });

  it("always has a Local LLM tab, empty with a hint, and never a made-up one", () => {
    const groups = providerGroups([provider("claude", "claude")], {
      preferredByKind: {},
      onManageLocal: () => {},
    });
    expect(groups.map((group) => [group.label, group.providers.length])).toEqual([
      ["Claude", 1],
      ["Local LLM", 0],
    ]);
    expect(groups[1]?.emptyText).toBe("등록된 Local LLM 없음");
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
