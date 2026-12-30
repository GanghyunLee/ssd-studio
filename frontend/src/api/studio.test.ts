import { describe, expect, it } from "vitest";
import { createFetchMock, terminalFixture, type FetchCall } from "../test/harness";
import { createHttpClient } from "./http";
import { createSessionState } from "./session";
import { createStudioApi, STUDIO_API_BASE, type StudioApi } from "./studio";

/** Records the request a call makes and returns an empty response of the expected shape. */
async function requestOf(call: (api: StudioApi) => Promise<unknown>): Promise<FetchCall> {
  const recorder = createFetchMock({});
  const fetch: typeof globalThis.fetch = async (input, init) => {
    await recorder.fetch(input, init);
    return new Response(recorder.calls[0]?.path.endsWith("/workspaces") ? "[]" : "{}", { status: 200 });
  };
  await call(createStudioApi(createHttpClient({ baseUrl: STUDIO_API_BASE, fetch })));
  const [request] = recorder.calls;
  if (!request) throw new Error("no request");
  return request;
}

const artifactInput = {
  name: "nvme-cli",
  kind: "program" as const,
  path: "build/nvme.exe",
  environment_id: "powershell",
  args: ["list"],
  cwd: null,
  description: null,
};

const commandInput = {
  name: "smart",
  kind: "command" as const,
  command: "nvme smart-log /dev/nvme0 | grep temp",
  environment_id: "wsl:Ubuntu",
  cwd: null,
  description: null,
};

const sshInput = {
  name: "lab",
  host: "10.0.0.5",
  port: 22,
  user: "qa",
  identity_file: null,
  remote_shell: "posix" as const,
  role: "test" as const,
};

const reviewInput = { path: "src/io.c", side: "add" as const, line: 2, text: "value", context: "+value", body: "검토" };
const reviewPath = "/api/studio/projects/p%201/workspaces/w%2F2/changes";

const cases: [string, (api: StudioApi) => Promise<unknown>, Omit<FetchCall, "search"> & { search?: string }][] = [
  ["bootstrap", (api) => api.bootstrap(), { method: "GET", path: "/api/studio/bootstrap", body: undefined }],
  [
    "serializes the Excel page URL and query parameters",
    (api) => api.getExcelPage("r/1", 20, 10, new AbortController().signal),
    { method: "GET", path: "/api/studio/excel/results/r%2F1", search: "?offset=20&limit=10", body: undefined },
  ],
  [
    "encodes both IDs in the DB favorite URL",
    (api) => api.deleteDbFavorite("a/b", "x #1"),
    { method: "DELETE", path: "/api/studio/db/sources/a%2Fb/favorites/x%20%231", body: undefined },
  ],
  ["listProjects", (api) => api.listProjects(), { method: "GET", path: "/api/studio/projects", body: undefined }],
  [
    "createProject",
    (api) => api.createProject({ path: "D:\\fw", name: "fw" }),
    { method: "POST", path: "/api/studio/projects", body: { path: "D:\\fw", name: "fw" } },
  ],
  ["renameProject", (api) => api.renameProject("p 1", "new"), { method: "PATCH", path: "/api/studio/projects/p%201", body: { name: "new" } }],
  ["deleteProject", (api) => api.deleteProject("p1"), { method: "DELETE", path: "/api/studio/projects/p1", body: undefined }],
  ["listWorkspaces", (api) => api.listWorkspaces("p1"), { method: "GET", path: "/api/studio/projects/p1/workspaces", body: undefined }],
  [
    "createWorktree",
    (api) => api.createWorktree("p1", { branch: "feat", new_branch: true, base: "main" }),
    { method: "POST", path: "/api/studio/projects/p1/worktrees", body: { branch: "feat", new_branch: true, base: "main" } },
  ],
  ["removeWorktree", (api) => api.removeWorktree("p1", "w2"), { method: "DELETE", path: "/api/studio/projects/p1/worktrees/w2", body: undefined, search: "" }],
  [
    "removeWorktree force",
    (api) => api.removeWorktree("p1", "w2", { force: true }),
    { method: "DELETE", path: "/api/studio/projects/p1/worktrees/w2", body: undefined, search: "?force=true" },
  ],
  [
    "removeWorktree closing its terminals",
    (api) => api.removeWorktree("p1", "w2", { closeTerminals: true }),
    { method: "DELETE", path: "/api/studio/projects/p1/worktrees/w2", body: undefined, search: "?close_terminals=true" },
  ],
  [
    "workspace changes",
    (api) => api.getWorkspaceChanges("p 1", "w/2"),
    { method: "GET", path: reviewPath, body: undefined },
  ],
  [
    "create a review comment",
    (api) => api.createReviewComment("p 1", "w/2", reviewInput),
    { method: "POST", path: `${reviewPath}/comments`, body: reviewInput },
  ],
  [
    "edit a review comment",
    (api) => api.updateReviewComment("p 1", "w/2", "c 1", "수정"),
    { method: "PATCH", path: `${reviewPath}/comments/c%201`, body: { body: "수정" } },
  ],
  [
    "delete a review comment",
    (api) => api.deleteReviewComment("p 1", "w/2", "c 1"),
    { method: "DELETE", path: `${reviewPath}/comments/c%201`, body: undefined },
  ],
  ["listEnvironments", (api) => api.listEnvironments(), { method: "GET", path: "/api/studio/environments", body: undefined, search: "" }],
  [
    "listEnvironments (refresh)",
    (api) => api.listEnvironments({ refresh: true }),
    { method: "GET", path: "/api/studio/environments", body: undefined, search: "?refresh=true" },
  ],
  [
    "getEnvironmentDisks",
    (api) => api.getEnvironmentDisks("wsl:Ubuntu"),
    { method: "GET", path: "/api/studio/environments/wsl%3AUbuntu/disks", body: undefined, search: "" },
  ],
  [
    "getEnvironmentDisks (refresh)",
    (api) => api.getEnvironmentDisks("ssh:h1", { refresh: true }),
    { method: "GET", path: "/api/studio/environments/ssh%3Ah1/disks", body: undefined, search: "?refresh=true" },
  ],
  ["listSshHosts", (api) => api.listSshHosts(), { method: "GET", path: "/api/studio/ssh-hosts", body: undefined }],
  ["createSshHost", (api) => api.createSshHost(sshInput), { method: "POST", path: "/api/studio/ssh-hosts", body: sshInput }],
  ["updateSshHost", (api) => api.updateSshHost("h1", sshInput), { method: "PUT", path: "/api/studio/ssh-hosts/h1", body: sshInput }],
  ["deleteSshHost", (api) => api.deleteSshHost("h1"), { method: "DELETE", path: "/api/studio/ssh-hosts/h1", body: undefined }],
  ["listDiscoveredSshHosts", (api) => api.listDiscoveredSshHosts(), { method: "GET", path: "/api/studio/ssh-hosts/discovered", body: undefined }],
  ["listTerminals", (api) => api.listTerminals(), { method: "GET", path: "/api/studio/terminals", body: undefined, search: "" }],
  [
    "listTerminals by workspace",
    (api) => api.listTerminals({ workspaceId: "w1" }),
    { method: "GET", path: "/api/studio/terminals", body: undefined, search: "?workspace_id=w1" },
  ],
  [
    "createTerminal",
    (api) => api.createTerminal({ environment_id: "wsl:Ubuntu", workspace_id: "w1", cols: 120, rows: 30 }),
    { method: "POST", path: "/api/studio/terminals", body: { environment_id: "wsl:Ubuntu", workspace_id: "w1", cols: 120, rows: 30 } },
  ],
  ["renameTerminal", (api) => api.renameTerminal("t1", "build"), { method: "PATCH", path: "/api/studio/terminals/t1", body: { title: "build" } }],
  ["closeTerminal", (api) => api.closeTerminal("t1"), { method: "DELETE", path: "/api/studio/terminals/t1", body: undefined }],
  [
    "takeoverTerminal",
    (api) => api.takeoverTerminal("t1", { interrupt: true }),
    { method: "POST", path: "/api/studio/terminals/t1/takeover", body: { interrupt: true } },
  ],
  [
    "setTerminalTestDevices",
    (api) => api.setTerminalTestDevices("t1", { devices: ["/dev/nvme1n1", "\\\\.\\PhysicalDrive2"], version: 3 }),
    {
      method: "PUT",
      path: "/api/studio/terminals/t1/test-devices",
      body: { devices: ["/dev/nvme1n1", "\\\\.\\PhysicalDrive2"], version: 3 },
    },
  ],
  [
    "setTerminalTestDevices from a disk list",
    (api) => api.setTerminalTestDevices("t1", { devices: ["/dev/nvme1"], version: 3, disks_version: 7 }),
    {
      method: "PUT",
      path: "/api/studio/terminals/t1/test-devices",
      body: { devices: ["/dev/nvme1"], version: 3, disks_version: 7 },
    },
  ],
  [
    "readTerminalOutput",
    (api) => api.readTerminalOutput("t1", { lines: 50 }),
    { method: "GET", path: "/api/studio/terminals/t1/output", body: undefined, search: "?lines=50" },
  ],
  ["listArtifacts", (api) => api.listArtifacts("p1"), { method: "GET", path: "/api/studio/projects/p1/artifacts", body: undefined }],
  ["createArtifact", (api) => api.createArtifact("p1", artifactInput), { method: "POST", path: "/api/studio/projects/p1/artifacts", body: artifactInput }],
  ["updateArtifact", (api) => api.updateArtifact("p1", "a1", artifactInput), { method: "PUT", path: "/api/studio/projects/p1/artifacts/a1", body: artifactInput }],
  ["deleteArtifact", (api) => api.deleteArtifact("p1", "a1"), { method: "DELETE", path: "/api/studio/projects/p1/artifacts/a1", body: undefined }],
  [
    "createArtifact (command line)",
    (api) => api.createArtifact("p1", commandInput),
    { method: "POST", path: "/api/studio/projects/p1/artifacts", body: commandInput },
  ],
  [
    "runArtifact",
    (api) => api.runArtifact("p1", "a1"),
    { method: "POST", path: "/api/studio/projects/p1/artifacts/a1/run", body: {} },
  ],
  [
    "runArtifact in a worktree with the terminal size",
    (api) => api.runArtifact("p1", "a1", { workspace_id: "w2", cols: 120, rows: 30 }),
    { method: "POST", path: "/api/studio/projects/p1/artifacts/a1/run", body: { workspace_id: "w2", cols: 120, rows: 30 } },
  ],
  [
    "exec",
    (api) => api.exec({ environment_id: "cmd", command: "ver" }),
    { method: "POST", path: "/api/studio/exec", body: { environment_id: "cmd", command: "ver" } },
  ],
  [
    "pickFolder",
    (api) => api.pickFolder({ initial: "D:\\work" }),
    { method: "POST", path: "/api/studio/dialogs/folder", body: { initial: "D:\\work" } },
  ],
  ["pickFolder (no initial)", (api) => api.pickFolder(), { method: "POST", path: "/api/studio/dialogs/folder", body: {} }],
  ["listAgentProviders", (api) => api.listAgentProviders(), { method: "GET", path: "/api/studio/agent/providers", body: undefined }],
];

describe("createStudioApi", () => {
  it.each(["", "{}", "[null]", "[{}]"])("rejects a malformed workspace response %j", async (body) => {
    const fetch = async () => new Response(body);
    const api = createStudioApi(createHttpClient({ baseUrl: STUDIO_API_BASE, fetch }));
    await expect(api.listWorkspaces("p1")).rejects.toMatchObject({ code: "invalid_response" });
  });

  it.each(cases)("%s", async (_name, call, expected) => {
    const request = await requestOf(call);
    expect({ method: request.method, path: request.path, body: request.body }).toEqual({
      method: expected.method,
      path: expected.path,
      body: expected.body,
    });
    if (expected.search !== undefined) expect(request.search).toBe(expected.search);
  });

  it("returns the artifact terminal the run opened", async () => {
    const terminal = terminalFixture({ id: "t7", artifact_id: "a1", command: "make test" });
    const { fetch } = createFetchMock({ "POST /api/studio/projects/p1/artifacts/a1/run": terminal });
    const api = createStudioApi(createHttpClient({ baseUrl: STUDIO_API_BASE, fetch }));
    await expect(api.runArtifact("p1", "a1", { workspace_id: "w1" })).resolves.toEqual(terminal);
  });

  it("has no capture or old terminal-run helpers (capture is agent-only)", () => {
    const api = createStudioApi(createHttpClient({ baseUrl: STUDIO_API_BASE, fetch: createFetchMock({}).fetch }));
    expect(api).not.toHaveProperty("captureArtifact");
    expect(api).not.toHaveProperty("runArtifactInTerminal");
  });

  it("expires the session on a 401 from any route", async () => {
    const session = createSessionState();
    const { fetch } = createFetchMock({
      "GET /api/studio/terminals": () => new Response(null, { status: 401 }),
    });
    const api = createStudioApi(createHttpClient({ baseUrl: STUDIO_API_BASE, fetch, onUnauthorized: session.expire }));
    await expect(api.listTerminals()).rejects.toMatchObject({ code: "unauthorized" });
    expect(session.isExpired()).toBe(true);
  });
});
