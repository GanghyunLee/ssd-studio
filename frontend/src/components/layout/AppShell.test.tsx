import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Message } from "@agent-loom/chat-ui";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SshHost } from "../../api";
import { Terminal as FakeXTerm } from "../../test/fakeXterm";
import { environmentFixture, FakeWebSocket, jsonResponse, projectFixture, renderStudio, terminalFixture, workspaceFixture } from "../../test/harness";
import { AppShell } from "./AppShell";
import { WORKSPACE_ID, WORKSPACE_PATH } from "../files/fileDrop";

vi.mock("@xterm/xterm", () => import("../../test/fakeXterm"));
vi.mock("@xterm/addon-fit", () => import("../../test/fakeXterm"));
vi.mock("@xterm/addon-web-links", () => import("../../test/fakeXterm"));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const mainAgent = "/dev-agent/w1/claude/api";
const featureAgent = "/dev-agent/w2/claude/api";
const mainWorkspace = "/api/studio/projects/p1/workspaces/w1";
const featureWorkspace = "/api/studio/projects/p1/workspaces/w2";
const routes = {
  "GET /api/studio/projects": [projectFixture()],
  "GET /api/studio/projects/p1/workspaces": [workspaceFixture(), workspaceFixture({
    id: "w2", path: "D:\\work\\firmware-x", kind: "worktree", branch: "feature/x", is_main: false,
  })],
  "GET /api/studio/agent/providers": {
    providers: [{ id: "claude", label: "Claude", kind: "claude", available: true }],
    config_path: "C:\\providers.yaml",
  },
  "GET /api/studio/agent/models/claude": { catalog: null },
  [`GET ${mainWorkspace}/files/status`]: [],
  [`GET ${featureWorkspace}/files/status`]: [],
};

function selectMain() {
  window.localStorage.setItem("ssd-studio.selection", JSON.stringify({ projectId: "p1", workspaceId: "w1" }));
}

function savedPlans(...titles: string[]): Message[] {
  return titles.flatMap((title, index): Message[] => [
    { role: "user", id: `u${index}`, content: "계획을 세워 줘" },
    {
      role: "assistant", id: `a${index}`, content: "",
      tool_calls: [{ id: `c${index}`, name: "ExitPlanMode", arguments: "{}" }],
    },
    {
      role: "tool", id: `t${index}`, tool_call_id: `c${index}`, tool_name: "ExitPlanMode", content: "ok",
      is_error: false, interaction: {
        kind: "exit_plan_mode", plan: `## ${title}`, status: "approved", mode: "default", feedback: null,
      },
    },
  ]);
}

async function openSavedPlan(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: /도구 1개/ }));
  await user.click(screen.getByRole("button", { name: /^ExitPlanMode/ }));
  await user.click(screen.getByRole("button", { name: "크게 보기" }));
}

function renderPlanRun(extraRoutes: Record<string, unknown> = {}) {
  selectMain();
  const cancelled = vi.fn();
  const encoder = new TextEncoder();
  let controller: ReadableStreamDefaultController<Uint8Array>;
  const send = (event: object) => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
  const { calls } = renderStudio(<AppShell />, { routes: {
    ...routes,
    [`GET ${mainAgent}/sessions`]: { sessions: [] },
    [`POST ${mainAgent}/sessions`]: { id: "s1", created_at: "2026-12-18T00:00:00Z" },
    [`POST ${mainAgent}/sessions/s1/messages`]: () => new Response(
      new ReadableStream<Uint8Array>({ start: (value) => { controller = value; }, cancel: cancelled }),
      { headers: { "Content-Type": "text/event-stream" } },
    ),
    [`POST ${mainAgent}/sessions/s1/cancel`]: { cancelled: true },
    ...extraRoutes,
  } });
  const requestPlan = (requestId: string, plan: string, runId = "r1") => send({
    type: "user_input_requested", run_id: runId, call_id: `call-${requestId}`, request_id: requestId,
    tool_name: "ExitPlanMode", expires_at: null,
    request: { kind: "exit_plan_mode", plan, modes: [{ id: "default", label: "일반" }], default_mode: "default" },
  });

  async function startRun(user: ReturnType<typeof userEvent.setup>, runId = "r1") {
    const sentMessages = () => calls.filter((call) => call.path === `${mainAgent}/sessions/s1/messages`).length;
    const expected = sentMessages() + 1;
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    composer.focus();
    await user.keyboard("계획 세워 줘{Enter}");
    await waitFor(() => expect(sentMessages()).toBe(expected));
    act(() => send({ type: "run_started", run_id: runId, session_id: "s1" }));
  }

  async function startPlan(user: ReturnType<typeof userEvent.setup>) {
    await startRun(user);
    act(() => requestPlan("p1", "## 검증 순서"));
    const opener = await screen.findByRole("button", { name: "크게 보기" });
    await user.click(opener);
    return { opener, centre: within(screen.getByRole("region", { name: "계획 크게 보기" })) };
  }
  return { send, requestPlan, cancelled, startPlan, startRun };
}

describe("AppShell", () => {
  it.each(["Dev Studio", "SSD Studio", "DB Studio", "Excel Studio"])("opens network settings from %s's Settings dialog", async (studio) => {
    const user = userEvent.setup();
    const saved = { proxy_mode: "system", proxy_url: null, no_proxy: "db.example", use_system_ca: true, ca_bundle: null };
    let finishSave!: () => void;
    const pending = new Promise<void>((resolve) => { finishSave = resolve; });
    const { calls } = renderStudio(<AppShell />, { routes: {
      "GET /api/settings/network": saved,
      "PUT /api/settings/network": async ({ body }: { body: object }) => {
        await pending;
        return { ...saved, ...body, restart_required: true };
      },
    } });
    await user.click(screen.getByRole("tab", { name: studio }));
    const opener = screen.getByRole("button", { name: "설정" });
    opener.focus();
    await user.keyboard("{Enter}");
    const settings = within(screen.getByRole("dialog", { name: "설정" }));
    await user.click(settings.getByRole("tab", { name: "네트워크" }));
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    expect(await settings.findByRole("radio", { name: /시스템 설정 사용/ })).toBeChecked();
    expect(settings.getByRole("textbox", { name: /프록시 제외 주소/ })).toHaveValue("db.example");
    await user.click(settings.getByRole("button", { name: "인증서" }));
    await user.type(settings.getByRole("textbox", { name: /추가 CA 번들 경로/ }), "C:/certs/company.pem");
    await user.click(settings.getByRole("button", { name: "저장" }));
    expect(settings.getByRole("tab", { name: "일반" })).toBeDisabled();
    expect(settings.getByRole("button", { name: "닫기" })).toBeDisabled();
    expect(settings.getByRole("button", { name: "인증서" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog", { name: "설정" })).toBeVisible();
    finishSave();
    expect(await settings.findByText("앱 재시작 후 저장된 설정이 적용됩니다.")).toBeVisible();
    expect(calls.find(({ method, path }) => method === "PUT" && path === "/api/settings/network")?.body)
      .toMatchObject({ proxy_mode: "system", no_proxy: "db.example", ca_bundle: "C:/certs/company.pem" });
    await user.keyboard("{Escape}");
    expect(opener).toHaveFocus();
  });

  it("switches studios by keyboard and preserves the SSD workspace and files tab", async () => {
    const user = userEvent.setup();
    selectMain();
    renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/db/sources": [{ id: "db1", name: "검증 DB", engine: "mysql", tls: true }],
    } });

    const workspace = await screen.findByRole("button", { name: /^main/, current: true });
    const dev = screen.getByRole("tab", { name: "Dev Studio", selected: true });
    expect(dev.querySelector("svg.lucide-code-xml")).toBeVisible();
    expect(screen.getByRole("tabpanel", { name: "Dev Studio" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Edge 새 창" })).toBeNull();
    expect(document.querySelector("iframe")).toBeNull();
    const ssd = screen.getByRole("tab", { name: "SSD Studio" });
    await user.click(ssd);
    const db = screen.getByRole("tab", { name: "DB Studio" });
    const excel = screen.getByRole("tab", { name: "Excel Studio" });
    expect(excel).toHaveTextContent(/^Excel Studio$/);
    const git = screen.getByRole("tab", { name: "Git Studio" });
    expect(within(screen.getByRole("tablist", { name: "스튜디오" })).getAllByRole("tab")).toEqual([dev, ssd, git, db, excel]);
    function expectStudioIcons() {
      expect(screen.getByRole("button", { name: "설정" })).toBeVisible();
      expect(ssd.querySelector("svg.ss-brand-mark")).toBeVisible();
      expect(db.querySelector("svg.lucide-database")).toBeVisible();
      expect(excel.querySelector("svg.lucide-file-spreadsheet")).toBeVisible();
    }
    expectStudioIcons();
    const ssdPanel = screen.getByRole("tabpanel", { name: "SSD Studio" });
    const files = screen.getByRole("tab", { name: "파일" });
    screen.getByRole("tab", { name: "에이전트", selected: true }).focus();
    await user.keyboard("{ArrowRight}");
    expect(files).toHaveFocus();
    ssd.focus();
    await user.keyboard("{ArrowRight}");
    expect(git).toHaveFocus();
    expect(screen.getByRole("tabpanel", { name: "Git Studio" })).toBeVisible();
    expect(screen.getByRole("complementary", { name: "Git 변경 사항" })).toBeVisible();
    await user.keyboard("{ArrowRight}");

    expect(db).toHaveFocus();
    expect(db).toHaveAttribute("aria-selected", "true");
    expectStudioIcons();
    expect(ssd).toHaveAttribute("tabindex", "-1");
    expect(ssdPanel).toHaveAttribute("inert");
    expect(ssdPanel).toHaveAttribute("hidden");
    const dbPanel = screen.getByRole("tabpanel", { name: "DB Studio" });
    const dbSidebar = screen.getByRole("complementary", { name: "DB 에이전트" });
    expect(dbPanel).toBeVisible();
    expect(dbSidebar).toBeVisible();
    expect(screen.queryByRole("complementary", { name: "에이전트" })).toBeNull();
    expect(screen.queryByRole("tab", { name: "파일" })).toBeNull();
    expect(screen.queryByRole("button", { name: "브라우저 미리보기" })).toBeNull();
    expect(screen.queryByLabelText("활성 터미널의 실행 대상")).toBeNull();
    expect(screen.getByRole("button", { name: /^main/, current: true })).toBe(workspace);

    await within(dbPanel).findByRole("option", { name: /검증 DB/ });
    await user.selectOptions(within(dbPanel).getByRole("combobox", { name: "데이터 소스" }), "db1");
    const sql = within(dbPanel).getByRole("textbox", { name: "SQL" });
    sql.focus();
    await user.keyboard("SELECT 1");
    expect(sql).toHaveValue("SELECT 1");
    db.focus();
    await user.keyboard("{ArrowRight}");
    expect(excel).toHaveFocus();
    expect(excel).toHaveAttribute("aria-selected", "true");
    expectStudioIcons();
    expect(screen.getByRole("tabpanel", { name: "Excel Studio" })).toBeVisible();
    expect(screen.getByRole("complementary", { name: "Excel 에이전트" })).toBeVisible();
    expect(dbPanel).toHaveAttribute("inert");
    expect(dbPanel).toHaveAttribute("hidden");
    expect(dbSidebar).toHaveAttribute("inert");
    expect(dbSidebar).toHaveAttribute("hidden");
    await user.keyboard("{ArrowLeft}");
    expect(db).toHaveFocus();
    expect(screen.getByRole("tabpanel", { name: "DB Studio" })).toBe(dbPanel);
    expect(screen.getByRole("complementary", { name: "DB 에이전트" })).toBe(dbSidebar);
    expect(within(dbPanel).getByRole("textbox", { name: "SQL" })).toBe(sql);
    expect(sql).toHaveValue("SELECT 1");
    await user.keyboard("{Home}");
    expect(dev).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(ssd).toHaveFocus();
    expect(screen.getByRole("tabpanel", { name: "SSD Studio" })).toBe(ssdPanel);
    expect(screen.getByRole("tab", { name: "파일", selected: true })).toBe(files);
    expect(screen.queryByRole("button", { name: "브라우저 미리보기" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Edge 새 창" })).toBeNull();
    await user.keyboard("{ArrowLeft}{ArrowLeft}");
    expect(excel).toHaveFocus();
    await user.keyboard("{Home}{End}");
    expect(excel).toHaveFocus();
    await user.click(excel);
    expect(excel).toHaveAttribute("aria-selected", "true");
  });

  it("suggests Edge URLs only from the active Dev run without launching automatically", async () => {
    const user = userEvent.setup();
    const { send, startRun } = renderPlanRun();
    await startRun(user);
    const preview = (call_id: string, url: string, run_id = "r1", is_error = false) =>
      act(() => send({ type: "tool_call_completed", run_id, call_id, tool_name: "mcp__host__preview_open",
        content: JSON.stringify({ url, status: "requested" }), is_error }));
    const page = "https://staging.example.com/app";
    preview("old", page, "old-run");
    preview("failed", page, "r1", true);
    preview("first", page);
    preview("first", "http://localhost:4173/duplicate");
    const suggestion = { name: "제안 주소 확인" };
    const button = await screen.findByRole("button", suggestion);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "Edge 새 창" })).toBeNull();
    await user.click(button);
    expect(screen.getByRole("textbox", { name: "웹 주소" })).toHaveValue(page);
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("tab", { name: "파일" }));
    preview("second", page);
    expect(await screen.findByRole("button", suggestion)).toBeVisible();
    await user.click(screen.getByRole("tab", { name: "에이전트" }));
    await user.click(screen.getByRole("button", { name: "새 대화" }));
    expect(screen.queryByRole("button", suggestion)).toBeNull();
    await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    preview("hidden", "http://localhost:4173/hidden");
    await user.click(screen.getByRole("tab", { name: "Dev Studio" }));
    expect(screen.queryByRole("button", suggestion)).toBeNull();
  });

  it("closes a background completion when reopening its original Studio and session", async () => {
    const user = userEvent.setup();
    const { startRun, send } = renderPlanRun({
      [`GET ${mainAgent}/sessions/s1`]: { id: "s1", messages: [
        { id: "u", role: "user", content: "계획 세워 줘" },
        { id: "a", role: "assistant", content: "기존 대화의 답변", tool_calls: [] },
      ] },
    });
    await startRun(user);
    await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    await user.click(screen.getByRole("tab", { name: "파일" }));
    const notices = within(screen.getByRole("region", { name: "작업 완료 알림" }));
    expect(notices.queryByRole("button")).toBeNull();
    act(() => send({ type: "run_completed", run_id: "r1" }));
    const open = await notices.findByRole("button", { name: /Dev Studio · Claude 작업 완료.*계획 세워 줘/ });
    expect(screen.getByRole("tab", { name: "SSD Studio", selected: true })).toBeVisible();
    await user.click(screen.getByRole("tab", { name: "Dev Studio" }));
    await user.click(screen.getByRole("tab", { name: "에이전트" }));
    await user.click(screen.getByRole("button", { name: "새 대화" }));
    await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    await user.click(screen.getByRole("tab", { name: "파일" }));
    expect(open).toBeVisible();
    await user.click(open);
    expect(screen.getByRole("tab", { name: "Dev Studio", selected: true })).toBeVisible();
    expect(screen.getByRole("tab", { name: "에이전트", selected: true })).toBeVisible();
    expect(await screen.findByText("기존 대화의 답변")).toBeVisible();
    expect(notices.queryByRole("button")).toBeNull();
  });

  it("dismisses one completion without losing the other Studio's conversation", async () => {
    const user = userEvent.setup();
    const { startRun, send } = renderPlanRun({
      "GET /agent/w1/claude/api/sessions": { sessions: [] },
      "POST /agent/w1/claude/api/sessions": { id: "ssd" },
      "POST /agent/w1/claude/api/sessions/ssd/messages": () => new Response(
        'data: {"type":"run_started","run_id":"r2","session_id":"ssd"}\n\ndata: {"type":"run_completed","run_id":"r2"}\n\n',
        { headers: { "Content-Type": "text/event-stream" } }),
    });
    await startRun(user);
    act(() => send({ type: "run_completed", run_id: "r1" }));
    const notices = within(screen.getByRole("region", { name: "작업 완료 알림" }));
    const dev = await notices.findByRole("button", { name: /Dev Studio.*계획 세워 줘/ });
    await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    (await screen.findByRole("textbox", { name: "메시지 입력" })).focus();
    await user.keyboard("디스크 확인{Enter}");
    const ssd = await notices.findByRole("button", { name: /SSD Studio.*디스크 확인/ });
    expect(dev).toBeVisible();
    await user.click(dev);
    expect(dev).not.toBeInTheDocument();
    expect(ssd).toBeVisible();
    await user.click(notices.getByRole("button", { name: "완료 알림 닫기" }));
    expect(ssd).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Dev Studio", selected: true })).toBeVisible();
    expect(within(screen.getByRole("log")).getByText("계획 세워 줘")).toBeVisible();
  });

  it.each(["open", "disable"])("synchronizes desktop notifications and handles %s without a duplicate browser notice", async (name) => {
    const user = userEvent.setup();
    const webview = Object.assign(new EventTarget(), { postMessage: vi.fn() });
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Edge SSDStudioDesktop");
    vi.stubGlobal("chrome", { webview });
    const { startRun, send } = renderPlanRun();
    await startRun(user);
    await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    act(() => send({ type: "run_completed", run_id: "r1" }));
    const expected = [{ id: 1, heading: "Dev Studio · Claude 작업 완료", title: "계획 세워 줘" }];
    const lastSnapshot = () => JSON.parse(webview.postMessage.mock.lastCall![0].slice("studio-completions:".length));
    await waitFor(() => expect(lastSnapshot()).toMatchObject({ items: expected, theme: "dark" }));
    const status = (shown: boolean, revision = lastSnapshot().revision) => act(() => {
      webview.dispatchEvent(new MessageEvent("message", { data: { type: "studio-completions-status", revision, shown } }));
    });
    const region = screen.getByRole("region", { name: "작업 완료 알림" });
    status(true, lastSnapshot().revision - 1);
    expect(region).not.toHaveAttribute("data-native");
    status(false);
    expect(screen.getByRole("button", { name: /Dev Studio · Claude 작업 완료/ })).toBeVisible();
    status(true);
    expect(region).toHaveAttribute("data-native");
    const darkRevision = lastSnapshot().revision;
    await user.click(screen.getByRole("button", { name: "설정" }));
    await user.click(screen.getByRole("radio", { name: "라이트" }));
    expect(lastSnapshot()).toMatchObject({ items: expected, theme: "light" });
    expect(lastSnapshot().revision).toBeGreaterThan(darkRevision);
    status(true, darkRevision);
    expect(region).not.toHaveAttribute("data-native");
    status(true);
    expect(region).toHaveAttribute("data-native");
    await user.keyboard("{Escape}");
    act(() => {
      webview.dispatchEvent(new MessageEvent("message", { data: { type: "studio-completion", action: name, id: 1 } }));
    });
    expect(lastSnapshot().items).toEqual([]);
    expect(region).toBeEmptyDOMElement();
    if (name === "open") {
      expect(screen.getByRole("tab", { name: "Dev Studio", selected: true })).toBeVisible();
      expect(screen.getByRole("tab", { name: "에이전트", selected: true })).toBeVisible();
      return;
    }
    expect(screen.getByRole("tab", { name: "SSD Studio", selected: true })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "설정" }));
    const toggle = screen.getByRole("checkbox", { name: "작업 완료 알림" });
    expect(toggle).not.toBeChecked();
    await user.click(toggle);
    expect(JSON.parse(localStorage.getItem("ssd-studio.preferences")!)).toMatchObject({ completionNotifications: true });
    expect(lastSnapshot().items).toEqual([]);
  });

  it("removes browser notices and saves the notification preference", async () => {
    const user = userEvent.setup();
    const { startRun, send } = renderPlanRun();
    await startRun(user);
    act(() => send({ type: "run_completed", run_id: "r1" }));
    await user.click(await screen.findByRole("button", { name: "작업 완료 알림 끄기" }));
    expect(screen.getByRole("region", { name: "작업 완료 알림" })).toBeEmptyDOMElement();
    expect(JSON.parse(localStorage.getItem("ssd-studio.preferences")!)).toMatchObject({ completionNotifications: false });
  });

  it.each(["run_failed", "run_cancelled"])("skips completion notices on %s", async (type) => {
    const user = userEvent.setup();
    const { startRun, send } = renderPlanRun();
    await startRun(user);
    act(() => send(type === "run_failed"
      ? { type, run_id: "r1", error: { code: "failed", message: "모의 작업 실패" } }
      : { type, run_id: "r1" }));
    if (type === "run_failed") expect(await screen.findByText(/모의 작업 실패/)).toBeVisible();
    await waitFor(() => expect(screen.queryByRole("button", { name: /대화 열기 · Dev Studio/ })).toBeNull());
    expect(screen.getByRole("region", { name: "작업 완료 알림" })).toBeEmptyDOMElement();
  });

  it("opens the matching Studio and chat from the tree when Dev and SSD share a panel key", async () => {
    const user = userEvent.setup();
    const { startRun, cancelled } = renderPlanRun({
      "GET /agent/w1/claude/api/sessions": { sessions: [] },
      "POST /agent/w1/claude/api/sessions": { id: "ssd" },
      "POST /agent/w1/claude/api/sessions/ssd/messages": () => new Response(new ReadableStream(), {
        headers: { "Content-Type": "text/event-stream" },
      }),
    });
    await startRun(user);
    await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    (await screen.findByRole("textbox", { name: "메시지 입력" })).focus();
    await user.keyboard("디스크 확인{Enter}");
    const ssd = await screen.findByRole("button", { name: /대화 열기 · SSD Studio.*디스크 확인/ });
    await user.click(screen.getByRole("tab", { name: "파일" }));
    const dev = screen.getByRole("button", { name: /대화 열기 · Dev Studio.*계획 세워 줘/ });
    dev.focus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("tab", { name: "Dev Studio", selected: true })).toBeVisible();
    expect(screen.getByRole("tab", { name: "에이전트", selected: true })).toBeVisible();
    expect(screen.getByRole("heading", { name: "에이전트" })).toHaveFocus();
    expect(within(screen.getByRole("log", { name: "대화 내용" })).getByText("계획 세워 줘")).toBeVisible();
    await user.click(ssd);
    expect(screen.getByRole("tab", { name: "SSD Studio", selected: true })).toBeVisible();
    expect(within(screen.getByRole("log", { name: "대화 내용" })).getByText("디스크 확인")).toBeVisible();
    expect(cancelled).not.toHaveBeenCalled();
  });

  it("keeps Dev and SSD drafts isolated and shares only the requested URL without query or hash", async () => {
    const user = userEvent.setup();
    selectMain();
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/terminals": [terminalFixture()],
      "GET /api/studio/agent/models/claude": { catalog: null },
    } });
    const composer = () => screen.getByRole("textbox", { name: "메시지 입력" });
    expect(screen.queryByRole("button", { name: /환경 그룹/ })).toBeNull();
    await screen.findByRole("textbox", { name: "메시지 입력" });
    composer().focus();
    await user.keyboard("수정 요청");
    expect(composer()).toHaveValue("수정 요청");
    await screen.findByRole("tab", { name: /PowerShell/ });
    const terminal = FakeXTerm.last();
    const url = "https://test.example.com/app?code=secret#token";
    const osc = terminal.options.linkHandler as { activate: (event: MouseEvent, url: string) => void };
    act(() => osc.activate(new MouseEvent("click"), "https://intranet/"));
    expect(screen.getByRole("textbox", { name: "웹 주소" })).toHaveValue("https://intranet/");
    await user.keyboard("{Escape}");
    act(() => terminal.openLink!(new MouseEvent("click"), url));
    expect(screen.getByRole("textbox", { name: "웹 주소" })).toHaveValue(url);
    await user.click(await screen.findByRole("button", { name: "주소 첨부" }));
    expect(composer()).toHaveValue("수정 요청\n\nhttps://test.example.com/app");
    expect(calls.some(({ path }) => path.startsWith("/agent/"))).toBe(false);
    await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    await waitFor(() => expect(composer()).toHaveValue(""));
    expect(terminal.options.linkHandler).toBeNull();
    const open = vi.spyOn(window, "open").mockReturnValue(null);
    act(() => terminal.openLink!(new MouseEvent("click"), url));
    expect(open).toHaveBeenCalledWith(url, "_blank", "noopener,noreferrer");
    expect(screen.queryByRole("dialog")).toBeNull();
    composer().focus();
    await user.keyboard("다른 초안");
    expect(composer()).toHaveValue("다른 초안");
    await user.click(screen.getByRole("tab", { name: "Dev Studio" }));
    expect(composer()).toHaveValue("수정 요청\n\nhttps://test.example.com/app");
    expect(calls.some(({ method }) => method === "POST")).toBe(false);
  });

  it("opens DB Studio without a project or Workspace", async () => {
    const user = userEvent.setup();
    renderStudio(<AppShell />, { routes: {
      "GET /api/studio/projects": [],
      "GET /api/studio/db/sources": [{ id: "db1", name: "독립 DB", engine: "oracle", tls: true }],
    } });
    await user.click(screen.getByRole("tab", { name: "DB Studio" }));
    const dbPanel = screen.getByRole("tabpanel", { name: "DB Studio" });
    expect(dbPanel).toBeVisible();
    await within(dbPanel).findByRole("option", { name: /독립 DB/ });
    await user.selectOptions(within(dbPanel).getByRole("combobox", { name: "데이터 소스" }), "db1");
    expect(within(dbPanel).getByRole("textbox", { name: "SQL" })).toBeEnabled();
    expect(within(dbPanel).getByRole("button", { name: "문서 연결" })).toBeDisabled();
    expect(screen.getByRole("complementary", { name: "DB 에이전트" })).toBeVisible();
    expect(screen.queryByRole("navigation", { name: "현재 위치" })).toBeNull();
    expect(screen.queryByRole("tab", { name: "파일" })).toBeNull();
  });

  it.each([false, true])("adds an SSH host from an open terminal with an existing host: %s", async (withHost) => {
    const user = userEvent.setup();
    selectMain();
    FakeWebSocket.reset();
    let hosts: SshHost[] = withHost ? [{
      id: "lab", name: "lab", host: "lab.example", port: 22, user: null, identity_file: null,
      remote_shell: "posix",
    }] : [];
    renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/terminals": [terminalFixture()],
      "GET /api/studio/environments": () => [
        environmentFixture(),
        ...hosts.map((host) => environmentFixture({
          id: `ssh:${host.id}`, kind: "ssh", location: "remote", label: host.name, detail: host.host,
        })),
      ],
      "GET /api/studio/ssh-hosts": () => hosts,
      "POST /api/studio/ssh-hosts": ({ body }: { body: unknown }) => {
        const host = { ...(body as Omit<SshHost, "id">), id: "rig" };
        hosts = [...hosts, host];
        return host;
      },
    } });

    const terminal = await screen.findByRole("tab", { name: /PowerShell/, selected: true });
    const events = FakeWebSocket.instances.find((socket) => socket.url.endsWith("/api/studio/events"));
    if (!events) throw new Error("events socket missing");
    act(() => events.open());

    const trigger = screen.getByRole("button", { name: "새 터미널" });
    await user.click(trigger);
    const remote = within(screen.getByRole("group", { name: "원격 SSH" }));
    await user.click(remote.getByRole("menuitem", { name: "SSH 호스트 추가…" }));

    const settings = within(screen.getByRole("dialog", { name: "설정" }));
    const form = within(settings.getByRole("form", { name: "새 SSH 호스트" }));
    const name = form.getByLabelText("이름");
    expect(name).toHaveFocus();
    await user.type(name, "rig");
    await user.type(form.getByLabelText("호스트"), "rig.example");
    await user.click(form.getByRole("button", { name: "추가" }));
    expect(await settings.findByText("rig")).toBeInTheDocument();
    expect(settings.getByRole("button", { name: "호스트 추가" })).toHaveFocus();
    act(() => events.receive({ type: "environments_changed" }));
    await user.click(settings.getByRole("button", { name: "닫기" }));

    expect(trigger).toHaveFocus();
    expect(screen.getByRole("tab", { name: /PowerShell/, selected: true })).toBe(terminal);
    await user.click(trigger);
    const updated = within(screen.getByRole("group", { name: "원격 SSH" }));
    expect(await updated.findByRole("menuitem", { name: /rig/ })).toBeEnabled();
  });

  it("refreshes the externally checked out branch without switching workspaces", async () => {
    const user = userEvent.setup();
    selectMain();
    let branch = "main";
    let fail = false;
    renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/projects": () => fail
        ? jsonResponse({ error: { code: "unavailable", message: "목록을 읽을 수 없습니다." } }, 503)
        : [projectFixture()],
      "GET /api/studio/projects/p1/workspaces": () => [workspaceFixture({ branch })],
      "GET /api/studio/terminals": [terminalFixture()],
    } });

    const location = within(await screen.findByRole("navigation", { name: "현재 위치" }));
    expect(await location.findByText("main")).toBeInTheDocument();
    const terminal = await screen.findByRole("tab", { name: /PowerShell/ });
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    const refresh = screen.getByRole("button", { name: "프로젝트 상태 새로고침" });

    branch = "feature/external";
    fail = true;
    await user.click(refresh);
    expect(await screen.findByText("프로젝트 목록을 불러오지 못했습니다")).toBeInTheDocument();
    expect(location.getByText("main")).toBeInTheDocument();

    fail = false;
    await user.click(refresh);
    expect(await location.findByText("feature/external")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "feature/external 1" })).toHaveAttribute("aria-current", "true");
    expect(screen.getByRole("tab", { name: /PowerShell/ })).toBe(terminal);
    expect(screen.getByRole("textbox", { name: "메시지 입력" })).toBe(composer);
    expect(screen.queryByText("프로젝트 목록을 불러오지 못했습니다")).not.toBeInTheDocument();
  });

  it("drops a tree path on the agent tab into the current draft without sending", async () => {
    const user = userEvent.setup();
    selectMain();
    const name = "설계 + #.md";
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainWorkspace}/files`]: { entries: [{ name, path: `docs/${name}`, kind: "file" }], truncated: false },
    } });
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    fireEvent.change(composer, { target: { value: "이 파일 확인" } });
    await user.click(screen.getByRole("tab", { name: "파일" }));
    const transfer = new Map<string, string>();
    const dataTransfer = {
      files: [],
      get types() { return [...transfer.keys()]; },
      setData: transfer.set.bind(transfer), getData: transfer.get.bind(transfer),
    };
    fireEvent.dragStart(await screen.findByRole("button", { name }), { dataTransfer });
    const tab = screen.getByRole("tab", { name: "에이전트" });
    fireEvent.dragOver(tab, { dataTransfer });
    expect(composer).toBeVisible();
    expect(composer).toHaveValue("이 파일 확인");
    fireEvent.drop(tab, { dataTransfer });
    expect(composer).toHaveFocus();
    await user.keyboard("해줘");
    expect(composer).toHaveValue(`이 파일 확인 "docs/${name}"해줘`);
    const unusual = 'docs/a "b"\n.md';
    transfer.set(WORKSPACE_PATH, unusual);
    fireEvent.drop(composer, { dataTransfer });
    expect(composer).toHaveValue(`이 파일 확인 "docs/${name}"해줘 ${JSON.stringify(unusual)}`);
    transfer.set(WORKSPACE_ID, "w2");
    fireEvent.drop(composer, { dataTransfer });
    expect(await screen.findByText(/파일을 가져온 Workspace/)).toBeVisible();
    expect(composer).toHaveValue(`이 파일 확인 "docs/${name}"해줘 ${JSON.stringify(unusual)}`);
    expect(calls.some((call) => call.path.endsWith("/messages"))).toBe(false);
  });

  it("inserts only desktop paths and keeps browser drafts intact without full paths", async () => {
    selectMain();
    renderStudio(<AppShell />, { routes });
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    const files = [new File(["private"], "a.txt"), new File([], "b c.png")];
    const dataTransfer = { types: ["Files"], files, getData: () => "" };
    fireEvent.change(composer, { target: { value: "확인" } });
    fireEvent.drop(composer, { dataTransfer });
    await screen.findByText(/경로로 복사/);
    expect(composer).toHaveValue("확인");

    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Edge SSDStudioDesktop");
    const paths = ["D:\\a.txt", "D:\\b c.png"];
    const webview = Object.assign(new EventTarget(), {
      postMessageWithAdditionalObjects: vi.fn((id: string) => {
        webview.dispatchEvent(new MessageEvent("message", { data: { id, paths } }));
      }),
    });
    vi.stubGlobal("chrome", { webview });
    fireEvent.drop(composer, { dataTransfer });
    expect(webview.postMessageWithAdditionalObjects).toHaveBeenCalledWith(expect.any(String), files);
    await waitFor(() => expect(composer).toHaveValue(`확인 ${paths[0]} "${paths[1]}"`));
  });

  it("loads only expanded folders, keeps the chat and terminal mounted, and reopens file tabs", async () => {
    const user = userEvent.setup();
    selectMain();
    FakeWebSocket.reset();
    const path = "docs/설계 + #.md";
    let docsKind = "directory";
    const listFiles = vi.fn(({ url }: { url: URL }) => ({ entries: url.searchParams.get("path") === "" ? [
      { name: "docs", path: "docs", kind: docsKind },
      { name: "readme.txt", path: "readme.txt", kind: "file" },
    ] : [{ name: "설계 + #.md", path, kind: "file" }], truncated: false }));
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/terminals": [terminalFixture()],
      [`GET ${mainWorkspace}/files`]: listFiles,
      [`GET ${mainWorkspace}/file`]: ({ url }: { url: URL }) => ({ path: url.searchParams.get("path"), text: "원본", version: "v1" }),
    } });
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    const terminal = await screen.findByRole("tab", { name: /PowerShell/ });
    const xterm = FakeXTerm.last();
    expect(listFiles).not.toHaveBeenCalled();

    screen.getByRole("tab", { name: "에이전트" }).focus();
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "파일" })).toHaveFocus();
    const docs = await screen.findByRole("button", { name: "docs" });
    expect(listFiles.mock.calls.map(([{ url }]) => url.searchParams.get("path"))).toEqual([""]);
    await user.click(docs);
    await user.click(await screen.findByRole("button", { name: "설계 + #.md" }));
    const editor = await screen.findByRole("textbox", { name: "파일 내용" });
    expect(editor).toHaveValue("원본");
    expect(screen.getByRole("tab", { name: "설계 + #.md" })).toHaveFocus();
    const opened = calls.find((call) => call.path === `${mainWorkspace}/file`);
    expect(new URLSearchParams(opened?.search).get("path")).toBe(path);
    expect(screen.queryByRole("region", { name: "터미널" })).toBeNull();
    expect(xterm.disposed).toBe(false);
    expect(screen.queryByRole("textbox", { name: "메시지 입력" })).toBeNull();

    await user.click(screen.getByRole("tab", { name: "에이전트" }));
    expect(screen.getByRole("textbox", { name: "메시지 입력" })).toBe(composer);
    await user.click(screen.getByRole("tab", { name: "파일" }));
    expect(docs).toHaveAttribute("aria-expanded", "true");
    await user.click(screen.getByRole("button", { name: "파일 트리 새로 고침" }));
    await waitFor(() => expect(listFiles).toHaveBeenCalledTimes(4));
    await user.click(screen.getByRole("button", { name: "readme.txt" }));
    expect(screen.getByRole("tab", { name: "readme.txt" })).toHaveFocus();
    expect(screen.getByRole("tab", { name: "설계 + #.md" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "터미널로 돌아가기" }));
    expect(screen.getByRole("tab", { name: /PowerShell/ })).toBe(terminal);
    await user.click(screen.getByRole("button", { name: "파일 편집기" }));
    expect(screen.getByRole("tab", { name: "readme.txt" })).toHaveAttribute("aria-selected", "true");

    docsKind = "file";
    await user.click(screen.getByRole("button", { name: "파일 트리 새로 고침" }));
    await waitFor(() => expect(docs).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "docs" })).not.toHaveAttribute("aria-expanded");
    expect(screen.queryByRole("button", { name: "설계 + #.md" })).toBeNull();
  });

  it("copies and opens a nested file from its context menu without opening an editor tab", async () => {
    const user = userEvent.setup();
    selectMain();
    const name = "설계 + #.md";
    const path = `docs/${name}`;
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainWorkspace}/files`]: ({ url }: { url: URL }) => ({
        entries: url.searchParams.get("path") === "docs" ? [{ name, path, kind: "file" }] :
          [{ name: "docs", path: "docs", kind: "directory" }],
        truncated: false,
      }),
      [`POST ${mainWorkspace}/open`]: () => new Response(null, { status: 204 }),
    } });

    await user.click(screen.getByRole("tab", { name: "파일" }));
    await user.click(await screen.findByRole("button", { name: "docs" }));
    const file = await screen.findByRole("button", { name });
    const openMenu = () => user.pointer({ keys: "[MouseRight]", target: file });
    const menu = () => within(screen.getByRole("menu", { name: `${path} 작업` }));

    await openMenu();
    await user.click(menu().getByRole("menuitem", { name: "경로 복사" }));
    expect(await navigator.clipboard.readText()).toBe(path);
    expect(file).toHaveFocus();
    await user.keyboard("{Shift>}{F10}{/Shift}");
    await user.click(menu().getByRole("menuitem", { name: "전체 경로 복사" }));
    expect(await navigator.clipboard.readText()).toBe(`${workspaceFixture().path}\\docs\\${name}`);

    await user.keyboard("{ContextMenu}");
    expect(menu().getByRole("menuitem", { name: "경로 복사" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(file).toHaveFocus();
    await openMenu();
    await user.click(menu().getByRole("menuitem", { name: "파일 탐색기" }));
    expect(calls.find((call) => call.path === `${mainWorkspace}/open`)?.body).toEqual({ app: "explorer", path });
    expect(screen.queryByRole("tab", { name })).not.toBeInTheDocument();
  });

  it("marks nested Git changes and updates the active workspace status after saving", async () => {
    const user = userEvent.setup();
    selectMain();
    const path = "docs/note.txt";
    let changes = [{ path: "docs/new.txt", status: "untracked" }];
    renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainWorkspace}/files`]: ({ url }: { url: URL }) => ({
        entries: url.searchParams.get("path") === "" ? [{ name: "docs", path: "docs", kind: "directory" }] :
          [{ name: "new.txt", path: "docs/new.txt", kind: "file" }, { name: "note.txt", path, kind: "file" }],
        truncated: false,
      }),
      [`GET ${mainWorkspace}/files/status`]: () => changes,
      [`GET ${mainWorkspace}/file`]: { path, text: "원본", version: "v1" },
      [`PUT ${mainWorkspace}/file`]: () => {
        changes = [...changes, { path, status: "modified" }];
        return { path, text: "수정본", version: "v2" };
      },
    } });
    await user.click(screen.getByRole("tab", { name: "파일" }));
    const folder = await screen.findByRole("button", { name: "docs" });
    await waitFor(() => expect(folder).toHaveAttribute("aria-description", "Git 변경 파일이 있는 폴더"));
    await user.click(folder);
    const untracked = await screen.findByRole("button", { name: "new.txt" });
    expect(untracked).toHaveAttribute("aria-description", "Git 미추적 파일");
    expect(within(untracked).getByText("U")).toBeVisible();
    const file = screen.getByRole("button", { name: "note.txt" });
    expect(file).not.toHaveAttribute("data-git-status");

    await user.click(file);
    fireEvent.change(await screen.findByRole("textbox", { name: "파일 내용" }), { target: { value: "수정본" } });
    await user.click(screen.getByRole("button", { name: "저장" }));
    await waitFor(() => expect(file).toHaveAttribute("aria-description", "Git 수정됨"));
    expect(within(file).getByText("M")).toBeVisible();

    changes = [];
    await user.click(screen.getByRole("button", { name: "파일 트리 새로 고침" }));
    await waitFor(() => expect(file).not.toHaveAttribute("data-git-status"));
    expect(folder).not.toHaveAttribute("data-git-status");
  });

  it("keeps dirty file tabs and saves scoped to their workspace while a save is in progress", async () => {
    const user = userEvent.setup();
    selectMain();
    const path = "memo.txt";
    const files = { entries: [{ name: path, path, kind: "file" }], truncated: false };
    let completeSave!: (result: object) => void;
    const save = vi.fn().mockReturnValueOnce(new Promise<object>((resolve) => { completeSave = resolve; }))
      .mockReturnValue({ path, text: "추가 편집", version: "main-3" });
    const { calls } = renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainWorkspace}/files`]: files,
      [`GET ${featureWorkspace}/files`]: files,
      [`GET ${mainWorkspace}/file`]: { path, text: "메인", version: "main-1" },
      [`GET ${featureWorkspace}/file`]: { path, text: "워크트리", version: "feature-1" },
      [`PUT ${mainWorkspace}/file`]: save,
    } });
    await user.click(screen.getByRole("tab", { name: "파일" }));
    await user.click(await screen.findByRole("button", { name: path }));
    const main = await screen.findByRole("textbox", { name: "파일 내용" });
    fireEvent.change(main, { target: { value: "저장 요청" } });
    screen.getByRole("tab", { name: path }).focus();
    await user.keyboard("{Control>}s{/Control}");
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    fireEvent.change(main, { target: { value: "추가 편집" } });

    await user.click(screen.getByRole("button", { name: "feature/x worktree" }));
    await user.click(await screen.findByRole("button", { name: path }));
    expect(await screen.findByRole("textbox", { name: "파일 내용" })).toHaveValue("워크트리");
    await act(async () => completeSave({ path, text: "저장 요청", version: "main-2" }));
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(false);

    await user.click(screen.getByRole("button", { name: "main" }));
    await user.click(screen.getByRole("button", { name: "파일 편집기" }));
    expect(screen.getByRole("textbox", { name: "파일 내용" })).toBe(main);
    expect(main).toHaveValue("추가 편집");
    await user.click(screen.getByRole("button", { name: "저장" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(calls.filter((call) => call.method === "PUT" && call.path === `${mainWorkspace}/file`)
      .map((call) => call.body)).toEqual([
      { text: "저장 요청", version: "main-1" },
      { text: "추가 편집", version: "main-2" },
    ]);
    await waitFor(() => expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true));
  });

  it("keeps a conflicting draft until the user confirms reloading or closing", async () => {
    const user = userEvent.setup();
    selectMain();
    const path = "config.ini";
    const read = vi.fn().mockReturnValueOnce({ path, text: "old", version: "v1" })
      .mockReturnValue({ path, text: "external", version: "v2" });
    renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainWorkspace}/files`]: { entries: [{ name: path, path, kind: "file" }], truncated: false },
      [`GET ${mainWorkspace}/file`]: read,
      [`PUT ${mainWorkspace}/file`]: () => jsonResponse({ error: { code: "file_changed", message: "외부에서 수정됨" } }, 409),
    } });
    await user.click(screen.getByRole("tab", { name: "파일" }));
    await user.click(await screen.findByRole("button", { name: path }));
    const editor = await screen.findByRole("textbox", { name: "파일 내용" });
    fireEvent.change(editor, { target: { value: "draft" } });
    await user.click(screen.getByRole("button", { name: "저장" }));
    expect(await screen.findByText("디스크의 파일이 변경되었습니다")).toBeInTheDocument();
    expect(editor).toHaveValue("draft");
    await user.click(screen.getByRole("button", { name: `${path} 닫기` }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "취소" }));
    expect(editor).toHaveValue("draft");

    await user.click(screen.getByRole("button", { name: "디스크에서 다시 읽기" }));
    expect(read).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "변경 버리고 다시 읽기" }));
    await waitFor(() => expect(editor).toHaveValue("external"));
    expect(screen.queryByText("디스크의 파일이 변경되었습니다")).toBeNull();

    await user.click(screen.getByRole("button", { name: `${path} 닫기` }));
    expect(screen.getByRole("region", { name: "터미널" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "파일" })).toHaveFocus();
  });

  it("keeps the plan and pending request across the file editor", async () => {
    const user = userEvent.setup();
    const { startPlan, cancelled } = renderPlanRun({
      [`GET ${mainWorkspace}/files`]: {
        entries: [{ name: "readme.md", path: "readme.md", kind: "file" }], truncated: false,
      },
      [`GET ${mainWorkspace}/file`]: { path: "readme.md", text: "# 파일", version: "v1" },
    });
    const { opener } = await startPlan(user);
    expect(screen.getByRole("region", { name: "계획 크게 보기" })).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "파일" }));
    await user.click(await screen.findByRole("button", { name: "readme.md" }));
    expect(await screen.findByRole("textbox", { name: "파일 내용" })).toHaveValue("# 파일");
    expect(screen.queryByRole("region", { name: "계획 크게 보기" })).toBeNull();
    await user.click(screen.getByRole("tab", { name: "에이전트" }));
    await user.click(opener);
    expect(screen.getByRole("region", { name: "계획 크게 보기" })).toHaveTextContent("대기 중");
    expect(screen.queryByRole("region", { name: "파일 편집기" })).toBeNull();
    expect(cancelled).not.toHaveBeenCalled();
  });

  it("uses the full centre for the shared terminal and the right sidebar for Dev and SSD chat", async () => {
    const user = userEvent.setup();
    selectMain();
    renderStudio(<AppShell />, { routes });
    const dev = screen.getByRole("tabpanel", { name: "Dev Studio" });
    const terminal = within(dev).getByRole("region", { name: "터미널" });
    expect(terminal.closest("[data-panel]")).toHaveAttribute("id", "centre");
    expect(within(dev).queryByRole("separator")).toBeNull();
    const composer = await screen.findByRole("textbox", { name: "메시지 입력" });
    expect(composer.closest("[data-panel]")).toHaveAttribute("id", "right");
    await waitFor(() => expect(composer).toBeEnabled());
    composer.focus();
    await user.keyboard("draft");
    expect(composer).toHaveValue("draft");

    await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    expect(screen.getByRole("region", { name: "터미널" })).toBe(terminal);
    const ssd = screen.getByRole("complementary", { name: "에이전트" });
    expect(ssd.closest("[data-panel]")).toHaveAttribute("id", "right");
    expect(ssd).not.toContainElement(composer);

    await user.click(screen.getByRole("tab", { name: "Dev Studio" }));
    expect(screen.getByRole("textbox", { name: "메시지 입력" })).toBe(composer);
    expect(composer).toHaveValue("draft");
    expect(screen.getByRole("region", { name: "터미널" })).toBe(terminal);
    expect(screen.queryByRole("region", { name: "실행 파일" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /실행 파일 패널/ })).not.toBeInTheDocument();
    expect(document.getElementById("ssd-studio-centre")).toBeNull();
  });

  it("ignores old sidebar widths and forgets the old centre split on start", () => {
    window.localStorage.setItem("ssd-studio.layout.centre", '{"terminals":68,"artifacts":32}');
    window.localStorage.setItem("react-resizable-panels:ssd-studio.layout.centre", '{"artifacts,terminals":{"layout":[68,32]}}');
    const savedColumns = "react-resizable-panels:ssd-studio.layout.columns";
    const savedLayout = '{"left":20,"centre":80,"right":0}';
    window.localStorage.setItem(savedColumns, savedLayout);
    const { container } = renderStudio(<AppShell />, { routes: {} });
    expect(container.querySelector<HTMLElement>("#right[data-panel]")?.style.flexGrow).not.toBe("0");
    expect(window.localStorage.getItem("ssd-studio.layout.centre")).toBeNull();
    expect(window.localStorage.getItem("react-resizable-panels:ssd-studio.layout.centre")).toBeNull();
    expect(window.localStorage.getItem(savedColumns)).toBe(savedLayout);
  });

  it("opens and replaces the centre plan, then restores focus on close or Escape", async () => {
    const user = userEvent.setup();
    selectMain();
    window.localStorage.setItem("ssd-studio.dev-agent.sessions", JSON.stringify({ "w1/claude": "s1" }));
    const { container } = renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainAgent}/sessions/s1`]: { id: "s1", messages: savedPlans("첫 계획", "다음 계획") },
    } });

    const terminals = await screen.findByText("열린 터미널이 없습니다");
    for (const group of await screen.findAllByRole("button", { name: /도구 1개/ })) await user.click(group);
    for (const row of screen.getAllByRole("button", { name: /^ExitPlanMode/ })) await user.click(row);

    const [first, second] = screen.getAllByRole("button", { name: "크게 보기" });
    first!.focus();
    await user.keyboard("{Enter}");
    const view = screen.getByRole("region", { name: "계획 크게 보기" });
    expect(view.parentElement).toBe(container.querySelector(".ss-centre-pane"));
    expect(container.querySelector(".alc-plan-dialog")).toBeNull();
    expect(within(view).getByRole("heading", { name: "계획 검토" })).toHaveFocus();
    expect(within(view).getByRole("heading", { name: "첫 계획" })).toHaveClass("alc-md-h2");

    await user.click(second!);
    expect(screen.getAllByRole("region", { name: "계획 크게 보기" })).toHaveLength(1);
    expect(within(view).queryByRole("heading", { name: "첫 계획" })).not.toBeInTheDocument();
    expect(within(view).getByRole("heading", { name: "다음 계획" })).toBeInTheDocument();
    expect(within(view).getByRole("heading", { name: "계획 검토" })).toHaveFocus();

    screen.getByRole("textbox", { name: "메시지 입력" }).focus();
    await user.keyboard("{Escape}");
    expect(view).toBeInTheDocument();

    const escapeListener = vi.fn();
    document.addEventListener("keydown", escapeListener);
    try {
      await user.pointer({ target: within(view).getByRole("status"), keys: "[MouseLeft]", coords: { clientX: 600, clientY: 200 } });
      expect(view).toHaveFocus();
      await user.keyboard("{Escape}");
    } finally {
      document.removeEventListener("keydown", escapeListener);
    }
    expect(escapeListener).not.toHaveBeenCalled();
    expect(view).not.toBeInTheDocument();
    expect(second).toHaveFocus();
    expect(screen.getByText("열린 터미널이 없습니다")).toBe(terminals);

    await user.click(first!);
    await user.click(within(screen.getByRole("region", { name: "계획 크게 보기" })).getByRole("button", { name: "닫기" }));
    expect(screen.queryByRole("region", { name: "계획 크게 보기" })).not.toBeInTheDocument();
    expect(first).toHaveFocus();
  });

  it("shows only the current workspace's plan and keeps the others when switching", async () => {
    const user = userEvent.setup();
    selectMain();
    window.localStorage.setItem("ssd-studio.dev-agent.sessions", JSON.stringify({ "w1/claude": "s1", "w2/claude": "s2" }));
    renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainAgent}/sessions/s1`]: { id: "s1", messages: savedPlans("메인 계획") },
      [`GET ${featureAgent}/sessions/s2`]: { id: "s2", messages: savedPlans("워크트리 계획") },
    } });

    await openSavedPlan(user);
    const feature = screen.getByRole("button", { name: "feature/x worktree" });
    const main = screen.getByRole("button", { name: "main" });
    await user.click(feature);
    expect(screen.queryByRole("region", { name: "계획 크게 보기" })).not.toBeInTheDocument();
    await openSavedPlan(user);
    expect(screen.getByRole("region", { name: "계획 크게 보기" })).toHaveTextContent("워크트리 계획");

    await user.click(main);
    expect(screen.getByRole("region", { name: "계획 크게 보기" })).toHaveTextContent("메인 계획");
    expect(within(screen.getByRole("region", { name: "계획 크게 보기" }))
      .getByRole("heading", { name: "계획 검토" })).not.toHaveFocus();
    await user.click(feature);
    expect(screen.getByRole("region", { name: "계획 크게 보기" })).toHaveTextContent("워크트리 계획");
  });

  it("updates a pending plan from the stream and returns to the agent if its card is gone", async () => {
    const user = userEvent.setup();
    const { send, startPlan } = renderPlanRun();
    const { opener, centre } = await startPlan(user);
    expect(centre.getByRole("status")).toHaveTextContent("대기 중");
    expect(centre.getByText("승인과 피드백은 에이전트 패널에서 보내세요.")).toBeInTheDocument();
    expect(centre.queryByRole("button", { name: "승인하고 실행" })).not.toBeInTheDocument();

    act(() => send({ type: "user_input_resolved", run_id: "r1", request_id: "p1", resolution: "approved" }));
    await waitFor(() => expect(centre.getByRole("status")).toHaveTextContent("승인됨"));
    expect(centre.queryByText("승인과 피드백은 에이전트 패널에서 보내세요.")).not.toBeInTheDocument();
    expect(opener).not.toBeInTheDocument();
    expect(centre.getByRole("heading", { name: "계획 검토" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("heading", { name: "에이전트" })).toHaveFocus();

    act(() => send({ type: "run_completed", run_id: "r1" }));
    await waitFor(() => expect(screen.getByRole("textbox", { name: "메시지 입력" })).toBeEnabled());
  });

  it("reports submission failures, shows rejected feedback and follows the next plan without moving focus", async () => {
    const user = userEvent.setup();
    let resolveFirst!: (response: Response) => void;
    const first = new Promise<Response>((resolve) => { resolveFirst = resolve; });
    const respond = vi.fn().mockReturnValueOnce(first)
      .mockReturnValueOnce(jsonResponse({ error: { code: "invalid_input", message: "다시 확인" } }, 422))
      .mockImplementation(() => new Response(null, { status: 204 }));
    const { send, requestPlan, startPlan } = renderPlanRun({
      [`POST ${mainAgent}/sessions/s1/runs/r1/inputs/p1`]: respond,
    });
    const { centre } = await startPlan(user);
    const card = within(screen.getByRole("region", { name: "계획 검토" }));
    await user.click(card.getByRole("button", { name: "계속 계획" }));
    const feedback = card.getByRole("textbox", { name: /무엇을 바꿀까요/ });
    feedback.focus();
    await user.keyboard("롤백 단계 추가{Escape}");
    expect(centre.getByRole("status")).toHaveTextContent("대기 중");

    const submit = card.getByRole("button", { name: "피드백 보내기" });
    await user.click(submit);
    expect(centre.getByRole("status")).toHaveTextContent("응답 보내는 중");
    await act(async () => resolveFirst(jsonResponse({ error: { code: "server_error", message: "실패" } }, 500)));
    expect(centre.getByRole("status")).toHaveTextContent("전송 실패");
    await user.click(submit);
    await waitFor(() => expect(centre.getByRole("status")).toHaveTextContent("응답 확인 필요"));
    await user.click(submit);
    expect(respond).toHaveBeenCalledTimes(3);

    act(() => send({ type: "user_input_resolved", run_id: "r1", request_id: "p1", resolution: "rejected" }));
    await waitFor(() => expect(centre.getByRole("status")).toHaveTextContent("계속 계획 요청됨"));
    expect(centre.getByText("롤백 단계 추가")).toBeInTheDocument();
    // Focus outside the chat panel (inside it, chat-ui moves focus to the arriving card).
    const outside = screen.getByRole("button", { name: /^main/, current: true });
    outside.focus();
    act(() => requestPlan("p2", "## 새 검증 순서"));
    expect(await centre.findByRole("heading", { name: "새 검증 순서" })).toBeInTheDocument();
    expect(centre.getByRole("status")).toHaveTextContent("대기 중");
    expect(centre.queryByText("롤백 단계 추가")).not.toBeInTheDocument();
    expect(outside).toHaveFocus();
  });

  it("keeps an explicitly opened rejected record when a live request arrives", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("ssd-studio.dev-agent.sessions", JSON.stringify({ "w1/claude": "s1" }));
    const messages = savedPlans("처리 기록의 계획").map((message): Message => (
      message.role === "tool" && message.interaction?.kind === "exit_plan_mode"
        ? { ...message, interaction: { ...message.interaction, status: "rejected", feedback: "이전 피드백" } }
        : message
    ));
    const { requestPlan, startRun } = renderPlanRun({
      [`GET ${mainAgent}/sessions/s1`]: { id: "s1", messages },
    });
    await openSavedPlan(user);
    const centre = within(screen.getByRole("region", { name: "계획 크게 보기" }));
    expect(centre.getByRole("status")).toHaveTextContent("계속 계획 요청됨");

    await startRun(user);
    act(() => requestPlan("p2", "## 진행 중인 계획"));
    const agent = within(screen.getByRole("complementary", { name: "에이전트" }));
    expect(await within(await agent.findByRole("region", { name: "계획 검토" }))
      .findByRole("heading", { name: "진행 중인 계획" })).toBeInTheDocument();
    expect(centre.getByRole("heading", { name: "처리 기록의 계획" })).toBeInTheDocument();
    expect(centre.getByText("이전 피드백")).toBeInTheDocument();
  });

  it("keeps the rejected request from the previous run in the same conversation", async () => {
    const user = userEvent.setup();
    const { send, requestPlan, startRun, startPlan } = renderPlanRun();
    const { centre } = await startPlan(user);
    act(() => {
      send({ type: "user_input_resolved", run_id: "r1", request_id: "p1", resolution: "rejected" });
      send({ type: "run_completed", run_id: "r1" });
    });
    await waitFor(() => expect(centre.getByRole("status")).toHaveTextContent("계속 계획 요청됨"));
    await waitFor(() => expect(screen.getByRole("textbox", { name: "메시지 입력" })).toBeEnabled());

    await startRun(user, "r2");
    act(() => requestPlan("p2", "## 다음 실행의 계획", "r2"));
    const card = await screen.findByRole("region", { name: "계획 검토" });
    expect(within(card).getByRole("heading", { name: "다음 실행의 계획" })).toBeInTheDocument();
    expect(centre.getByRole("heading", { name: "검증 순서" })).toBeInTheDocument();
  });

  it("marks the request closed when stopping cancels the stream", async () => {
    const user = userEvent.setup();
    const { cancelled, startPlan } = renderPlanRun();
    const { centre } = await startPlan(user);
    await user.click(screen.getByRole("button", { name: "중지" }));
    await waitFor(() => expect(cancelled).toHaveBeenCalledTimes(1));
    expect(centre.getByRole("status")).toHaveTextContent("요청 종료됨");
  });

  it("closes the centre view on session switch and on a new conversation", async () => {
    const user = userEvent.setup();
    selectMain();
    window.localStorage.setItem("ssd-studio.dev-agent.sessions", JSON.stringify({ "w1/claude": "s1" }));
    renderStudio(<AppShell />, { routes: {
      ...routes,
      [`GET ${mainAgent}/sessions`]: { sessions: [{ id: "s2", title: "다른 대화", message_count: 3,
        updated_at: "2026-12-18T00:00:00Z" }] },
      [`GET ${mainAgent}/sessions/s1`]: { id: "s1", messages: savedPlans("첫 대화 계획") },
      [`GET ${mainAgent}/sessions/s2`]: { id: "s2", messages: savedPlans("다른 대화 계획") },
    } });
    await openSavedPlan(user);
    await user.click(screen.getByRole("button", { name: "대화 기록" }));
    const otherSession = await screen.findByRole("button", { name: /^다른 대화.*메시지 3개/ });
    otherSession.focus();
    await user.keyboard("{Enter}");
    expect(screen.queryByRole("region", { name: "계획 크게 보기" })).not.toBeInTheDocument();
    await openSavedPlan(user);
    const centre = screen.getByRole("region", { name: "계획 크게 보기" });
    expect(centre).toHaveTextContent("다른 대화 계획");
    expect(within(centre).getByRole("heading", { name: "계획 검토" })).toHaveFocus();
    // 프로그램에서 대화를 초기화할 때처럼 초점을 옮기지 않고 동작을 실행한다.
    fireEvent.click(screen.getByRole("button", { name: "새 대화" }));
    expect(screen.queryByRole("region", { name: "계획 크게 보기" })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "에이전트" })).toHaveFocus();
  });

  it.each(["Dev", "SSD"])("keeps the terminal socket and restores focus with the %s sidebar collapsed", async (studio) => {
    const dev = studio === "Dev";
    const user = userEvent.setup();
    selectMain();
    FakeWebSocket.reset();
    FakeXTerm.reset();
    // jsdom에는 실제 패널 너비와 리사이즈 알림이 없다.
    const resize = new Map<Element, () => void>();
    class PanelResizeObserver implements ResizeObserver {
      constructor(private callback: ResizeObserverCallback) {}
      observe(target: Element) {
        resize.set(target, () => this.callback([{
          target, contentRect: target.getBoundingClientRect(),
          borderBoxSize: [{ inlineSize: 0, blockSize: 600 }], contentBoxSize: [], devicePixelContentBoxSize: [],
        }], this));
      }
      unobserve(target: Element) { resize.delete(target); }
      disconnect() {}
    }
    vi.stubGlobal("ResizeObserver", PanelResizeObserver);
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(function (this: HTMLElement) {
      if (this.hasAttribute("data-panel")) return this.style.flexGrow === "0" ? 0 : 400;
      return 0;
    });
    const agent = dev ? mainAgent : "/agent/w1/claude/api";
    window.localStorage.setItem(dev ? "ssd-studio.dev-agent.sessions" : "ssd-studio.agent.sessions",
      JSON.stringify({ "w1/claude": "s1" }));
    const { container } = renderStudio(<AppShell />, { routes: {
      ...routes,
      "GET /api/studio/terminals": [terminalFixture()],
      "GET /api/studio/agent/models/claude": { catalog: null },
      [`GET ${agent}/sessions/s1`]: { id: "s1", messages: savedPlans("터미널 검증 계획") },
    } });
    if (!dev) await user.click(screen.getByRole("tab", { name: "SSD Studio" }));
    const terminal = await screen.findByRole("tab", { name: /PowerShell/ });
    const sockets = () => FakeWebSocket.instances.filter((socket) => socket.url.endsWith("/terminals/t1/ws"));
    await waitFor(() => expect(sockets()).toHaveLength(1));
    const [socket] = sockets();
    const xterm = FakeXTerm.last();
    act(() => socket!.open());
    await openSavedPlan(user);
    expect(xterm.disposed).toBe(false);
    expect(socket!.readyState).toBe(1);

    const collapse = screen.getByRole("button", { name: "에이전트 패널 닫기" });
    collapse.focus();
    await user.keyboard("{Enter}");
    const panel = container.querySelector<HTMLDivElement>("#right[data-panel]")!;
    expect(panel.style.flexGrow).toBe("0");
    const notifyResize = resize.get(panel);
    expect(notifyResize).toBeDefined();
    act(() => notifyResize?.());
    const toggle = await screen.findByRole("button", { name: "에이전트 패널 열기" });
    await user.click(within(screen.getByRole("region", { name: "계획 크게 보기" })).getByRole("button", { name: "닫기" }));
    expect(toggle).toHaveFocus();
    expect(screen.getByRole("tab", { name: /PowerShell/ })).toBe(terminal);
    expect(FakeXTerm.last()).toBe(xterm);
    expect(xterm.disposed).toBe(false);
    expect(sockets()).toEqual([socket]);
    expect(socket!.readyState).toBe(1);
  });
});
