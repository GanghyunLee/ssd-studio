import { render, type RenderResult } from "@testing-library/react";
import type { ReactNode } from "react";
import { vi } from "vitest";
import type { Bootstrap, Environment, Project, Terminal, Workspace } from "../api";
import { createHttpClient } from "../api/http";
import { createSessionState } from "../api/session";
import { createStudioApi, STUDIO_API_BASE } from "../api/studio";
import { ShellContext, type ShellActions } from "../components/layout/shellContext";
import { ToastProvider } from "../components/ui/Toasts";
import { AgentActivityProvider } from "../state/agentActivity";
import { CatalogProvider } from "../state/catalog";
import { EventsProvider } from "../state/events";
import { PreferencesProvider } from "../state/preferences";
import { ProjectsProvider } from "../state/projects";
import { SelectionProvider } from "../state/selection";
import { StudioDepsProvider, type StudioDeps } from "../state/StudioContext";
import { TerminalsProvider } from "../state/terminals";

// ---- WebSocket double ------------------------------------------------------------------------

export class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  readyState = 0;
  sent: string[] = [];
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  readonly url: string;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  static reset(): void {
    FakeWebSocket.instances = [];
  }

  static last(): FakeWebSocket {
    const socket = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];
    if (!socket) throw new Error("no socket created");
    return socket;
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {
    this.readyState = 3;
  }

  // Test controls
  open(): void {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  receive(message: unknown): void {
    this.onmessage?.(new MessageEvent("message", { data: typeof message === "string" ? message : JSON.stringify(message) }));
  }

  /** Server/network closed the socket (default: abnormal closure). */
  drop(code = 1006): void {
    this.readyState = 3;
    this.onclose?.(new CloseEvent("close", { code }));
  }

  sentMessages(): unknown[] {
    return this.sent.map((text) => JSON.parse(text) as unknown);
  }
}

export const createFakeSocket = (url: string) => new FakeWebSocket(url) as unknown as WebSocket;

// ---- fetch double ----------------------------------------------------------------------------

export type RouteHandler = (request: { url: URL; method: string; body: unknown }) => unknown;

export interface FetchCall {
  projectId?: string;
  method: string;
  path: string;
  search: string;
  body: unknown;
  /** Only present when the request was given an `AbortSignal`. */
  signal?: AbortSignal;
}

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/**
 * `fetch` answering `"<METHOD> <path>"` routes (path without query). A handler may return a
 * `Response` or a JSON-serialisable value, or a promise of either. Unknown routes answer 404 with the error shape.
 * Like the real `fetch`, a request whose `AbortSignal` fires before the answer rejects with an `AbortError`.
 */
export function createFetchMock(routes: Record<string, unknown | RouteHandler>) {
  const calls: FetchCall[] = [];
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(String(input), "http://127.0.0.1:5173");
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? (JSON.parse(init.body) as unknown) : undefined;
    const signal = init?.signal ?? undefined;
    const projectId = new Headers(init?.headers).get("X-Studio-Project");
    calls.push({ method, path: url.pathname, search: url.search, body, ...(signal ? { signal } : {}), ...(projectId ? { projectId } : {}) });
    const answer = (async () => {
      const route = routes[`${method} ${url.pathname}`];
      if (route === undefined) {
        return jsonResponse({ error: { code: "not_found", message: `no route ${method} ${url.pathname}` } }, 404);
      }
      // A handler may also return a promise (e.g. to hold a response back).
      const result: unknown = await (typeof route === "function" ? (route as RouteHandler)({ url, method, body }) : route);
      return result instanceof Response ? result : jsonResponse(result);
    })();
    if (!signal) return answer;
    return new Promise<Response>((resolve, reject) => {
      const abort = () => reject(new DOMException("The operation was aborted.", "AbortError"));
      if (signal.aborted) abort();
      signal.addEventListener("abort", abort, { once: true });
      answer.then(resolve, reject).finally(() => signal.removeEventListener("abort", abort));
    });
  });
  return { fetch: fetchMock as unknown as typeof fetch, calls };
}

// ---- Fixtures --------------------------------------------------------------------------------

export const bootstrapFixture: Bootstrap = {
  user: { name: "Test User" },
  host: { os: "Windows", hostname: "devbox" },
  version: "0.1.0",
  features: { freeze_dry: false, vm: false, sds_cli: false, codex: false },
  claude_shell_environments: { Bash: "gitbash", PowerShell: "powershell" },
};

export function environmentFixture(overrides: Partial<Environment> = {}): Environment {
  return {
    id: "powershell",
    kind: "powershell",
    label: "PowerShell",
    location: "local",
    detail: "",
    available: true,
    ...overrides,
  };
}

export function projectFixture(overrides: Partial<Project> = {}): Project {
  return { id: "p1", name: "firmware", path: "D:\\work\\firmware", is_git: true, exists: true, ...overrides };
}

export function workspaceFixture(overrides: Partial<Workspace> = {}): Workspace {
  return {
    id: "w1",
    project_id: "p1",
    path: "D:\\work\\firmware",
    kind: "root",
    branch: "main",
    head: "abcdef1234",
    is_main: true,
    locked: false,
    prunable: false,
    checkout_available: true,
    ...overrides,
  };
}

export function terminalFixture(overrides: Partial<Terminal> = {}): Terminal {
  return {
    id: "t1",
    title: "PowerShell",
    environment: environmentFixture(),
    workspace_id: "w1",
    cwd: "D:\\work\\firmware",
    status: "running",
    exit_code: null,
    created_at: "2026-12-17T00:00:00Z",
    controller: "none",
    agent_command: null,
    test_devices: [],
    test_devices_version: 0,
    disk_allowlist_enabled: false,
    require_disk_inventory: false,
    artifact_id: null,
    command: null,
    ...overrides,
  };
}

// ---- Render ----------------------------------------------------------------------------------

export interface StudioRenderOptions {
  routes: Record<string, unknown | RouteHandler>;
  reactStrictMode?: boolean;
  shell?: Partial<ShellActions>;
  /** Default: `bootstrapFixture` (a Windows server). */
  bootstrap?: Bootstrap;
}

export function renderStudio(ui: ReactNode, { routes, shell, bootstrap = bootstrapFixture, reactStrictMode }: StudioRenderOptions) {
  const session = createSessionState();
  const { fetch, calls } = createFetchMock({
    "GET /api/studio/bootstrap": bootstrap,
    "GET /api/studio/projects": [],
    "GET /api/studio/environments": [],
    "GET /api/studio/terminals": [],
    "GET /api/studio/agent/providers": { providers: [], config_path: "C:\\Users\\qa\\AppData\\Local\\SSDStudio\\providers.yaml" },
    ...routes,
  });
  const deps: StudioDeps = {
    api: createStudioApi(createHttpClient({ baseUrl: STUDIO_API_BASE, fetch, onUnauthorized: session.expire })),
    session,
    createSocket: createFakeSocket,
    fetch,
  };
  const shellActions: ShellActions = { openSettings: vi.fn(), ...shell };
  const result: RenderResult = render(
    <StudioDepsProvider deps={deps}>
      <PreferencesProvider>
        <ToastProvider>
          <EventsProvider>
            <CatalogProvider bootstrap={bootstrap}>
              <ProjectsProvider>
                <TerminalsProvider>
                  <SelectionProvider>
                    <AgentActivityProvider>
                      <ShellContext.Provider value={shellActions}>{ui}</ShellContext.Provider>
                    </AgentActivityProvider>
                  </SelectionProvider>
                </TerminalsProvider>
              </ProjectsProvider>
            </CatalogProvider>
          </EventsProvider>
        </ToastProvider>
      </PreferencesProvider>
    </StudioDepsProvider>,
    { reactStrictMode },
  );
  return { ...result, calls, session, shell: shellActions };
}

export function runtimeFixture(kind: string, selected: string, models = [selected]) {
  return { catalog: {
    provider: kind, label: kind, auth_methods: [], permission_modes: [], efforts: [],
    defaults: { model: selected, effort: null, permission_mode: null, auth: null, fast: false, thinking: null },
    models: models.map((id) => ({ id, label: id, available: true, efforts: [], supports_fast: false })),
  } };
}
