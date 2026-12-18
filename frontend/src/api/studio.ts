import type { HttpClient } from "./http";
import type {
  AgentProviderCatalog,
  Artifact,
  ArtifactInput,
  ArtifactRunInput,
  ArtifactTerminalRun,
  Bootstrap,
  CreateProjectInput,
  CreateTerminalInput,
  CreateWorktreeInput,
  DiscoveredSshHost,
  Environment,
  EnvironmentRole,
  ExecInput,
  ExecResult,
  Project,
  SshHost,
  SshHostInput,
  TakeoverInput,
  Terminal,
  Workspace,
  WorktreeRemoval,
} from "./types";

/** Base path of the REST API (architecture.md §4.2). */
export const STUDIO_API_BASE = "/api/studio";

const seg = encodeURIComponent;

/** Typed client for every `/api/studio` route. */
export function createStudioApi(http: HttpClient) {
  const projectPath = (projectId: string) => `/projects/${seg(projectId)}`;
  const artifactPath = (projectId: string, artifactId: string) =>
    `${projectPath(projectId)}/artifacts/${seg(artifactId)}`;
  const terminalPath = (terminalId: string) => `/terminals/${seg(terminalId)}`;

  return {
    bootstrap: (signal?: AbortSignal) => http.get<Bootstrap>("/bootstrap", { signal }),

    // Projects and workspaces
    listProjects: (signal?: AbortSignal) => http.get<Project[]>("/projects", { signal }),
    createProject: (input: CreateProjectInput) => http.post<Project>("/projects", input),
    renameProject: (projectId: string, name: string) =>
      http.patch<Project>(projectPath(projectId), { name }),
    /** Unregisters the project. Files on disk are not touched. */
    deleteProject: (projectId: string) => http.delete(projectPath(projectId)),
    listWorkspaces: (projectId: string, signal?: AbortSignal) =>
      http.get<Workspace[]>(`${projectPath(projectId)}/workspaces`, { signal }),
    createWorktree: (projectId: string, input: CreateWorktreeInput) =>
      http.post<Workspace>(`${projectPath(projectId)}/worktrees`, input),
    /**
     * 409 `worktree_in_use` while one of its terminals runs, unless `closeTerminals` (the server
     * then closes every terminal of that workspace first). `force` also discards local changes.
     */
    removeWorktree: (
      projectId: string,
      workspaceId: string,
      options: { force?: boolean; closeTerminals?: boolean } = {},
    ) =>
      http.delete<WorktreeRemoval>(`${projectPath(projectId)}/worktrees/${seg(workspaceId)}`, {
        query: {
          force: options.force || undefined,
          close_terminals: options.closeTerminals || undefined,
        },
      }),

    // Environments and SSH hosts
    /** `refresh: true` re-detects local shells and WSL distributions first. */
    listEnvironments: (options: { refresh?: boolean; signal?: AbortSignal } = {}) =>
      http.get<Environment[]>("/environments", {
        query: options.refresh ? { refresh: true } : undefined,
        signal: options.signal,
      }),
    /**
     * Role of a local or WSL environment (SSH hosts take theirs from the host form). The server
     * announces `environments_changed`; switching to `dev` clears its terminals' test devices.
     */
    setEnvironmentRole: (environmentId: string, role: EnvironmentRole) =>
      http.put<Environment>(`/environments/${seg(environmentId)}/role`, { role }),
    listSshHosts: (signal?: AbortSignal) => http.get<SshHost[]>("/ssh-hosts", { signal }),
    createSshHost: (input: SshHostInput) => http.post<SshHost>("/ssh-hosts", input),
    updateSshHost: (hostId: string, input: SshHostInput) =>
      http.put<SshHost>(`/ssh-hosts/${seg(hostId)}`, input),
    deleteSshHost: (hostId: string) => http.delete(`/ssh-hosts/${seg(hostId)}`),
    listDiscoveredSshHosts: (signal?: AbortSignal) =>
      http.get<DiscoveredSshHost[]>("/ssh-hosts/discovered", { signal }),

    // Terminals
    listTerminals: (options: { workspaceId?: string; signal?: AbortSignal } = {}) =>
      http.get<Terminal[]>("/terminals", {
        query: { workspace_id: options.workspaceId },
        signal: options.signal,
      }),
    createTerminal: (input: CreateTerminalInput) => http.post<Terminal>("/terminals", input),
    renameTerminal: (terminalId: string, title: string) =>
      http.patch<Terminal>(terminalPath(terminalId), { title }),
    closeTerminal: (terminalId: string) => http.delete(terminalPath(terminalId)),
    takeoverTerminal: (terminalId: string, input: TakeoverInput) =>
      http.post<Terminal>(`${terminalPath(terminalId)}/takeover`, input),
    /**
     * Replaces the terminal's whole test-device list (add and remove both go through this).
     * `version` is the `test_devices_version` the list was edited from. 409
     * `test_devices_changed` when the server's list moved on since (e.g. it cleared it), and
     * `environment_not_test` / `terminal_exited`; the server trims and de-duplicates entries.
     */
    setTerminalTestDevices: (terminalId: string, devices: string[], version: number) =>
      http.put<Terminal>(`${terminalPath(terminalId)}/test-devices`, { devices, version }),
    readTerminalOutput: (terminalId: string, options: { lines?: number } = {}) =>
      http.get<{ text: string }>(`${terminalPath(terminalId)}/output`, {
        query: { lines: options.lines },
      }),

    // Artifacts
    listArtifacts: (projectId: string, signal?: AbortSignal) =>
      http.get<Artifact[]>(`${projectPath(projectId)}/artifacts`, { signal }),
    createArtifact: (projectId: string, input: ArtifactInput) =>
      http.post<Artifact>(`${projectPath(projectId)}/artifacts`, input),
    updateArtifact: (projectId: string, artifactId: string, input: ArtifactInput) =>
      http.put<Artifact>(artifactPath(projectId, artifactId), input),
    deleteArtifact: (projectId: string, artifactId: string) =>
      http.delete(artifactPath(projectId, artifactId)),
    /**
     * `mode: "terminal"`: types the command into `terminalId` (same environment, running, not
     * agent-controlled) or into a new terminal filed under `workspaceId`. SSH artifacts need a
     * logged-in `terminalId`. Relative artifact paths resolve against `workspaceId`'s folder.
     */
    runArtifactInTerminal: (
      projectId: string,
      artifactId: string,
      input: { args?: string[]; terminalId?: string; workspaceId?: string },
    ) =>
      http.post<ArtifactTerminalRun>(`${artifactPath(projectId, artifactId)}/run`, {
        mode: "terminal",
        ...(input.args ? { args: input.args } : {}),
        ...(input.terminalId ? { terminal_id: input.terminalId } : {}),
        ...(input.workspaceId ? { workspace_id: input.workspaceId } : {}),
      } satisfies ArtifactRunInput),
    /** `mode: "capture"`: non-interactive run with separate stdout/stderr, in `workspaceId`'s folder. */
    captureArtifact: (
      projectId: string,
      artifactId: string,
      input: { args?: string[]; timeout?: number; workspaceId?: string },
      signal?: AbortSignal,
    ) =>
      http.post<ExecResult>(
        `${artifactPath(projectId, artifactId)}/run`,
        {
          mode: "capture",
          ...(input.args ? { args: input.args } : {}),
          ...(input.workspaceId ? { workspace_id: input.workspaceId } : {}),
          ...(input.timeout !== undefined ? { timeout: input.timeout } : {}),
        } satisfies ArtifactRunInput,
        { signal },
      ),

    exec: (input: ExecInput, signal?: AbortSignal) =>
      http.post<ExecResult>("/exec", input, { signal }),

    listAgentProviders: (signal?: AbortSignal) =>
      http.get<AgentProviderCatalog>("/agent/providers", { signal }),
  };
}

export type StudioApi = ReturnType<typeof createStudioApi>;
