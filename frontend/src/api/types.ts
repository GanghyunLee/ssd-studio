/**
 * SSD Studio wire types. Mirrors `src/ssd_studio/models.py` and docs/architecture.md §3.3, §4.
 * Field names stay snake_case, exactly as the backend sends them.
 */

export type EnvironmentKind = "powershell" | "cmd" | "gitbash" | "wsl" | "ssh" | "bash";
/** Execution target. Drives the colour/icon of every environment badge. */
export type Location = "local" | "wsl" | "remote";
export type ShellFamily = "posix" | "powershell" | "cmd";
export type Controller = "none" | "user" | "agent";
/**
 * What the user said the machine is for: `dev` (development PC) or `test` (a PC with real test
 * SSDs). Studio never guesses it; only `test` terminals can have designated test devices.
 */
export type EnvironmentRole = "dev" | "test";

export interface Project {
  id: string;
  name: string;
  path: string;
  is_git: boolean;
  exists: boolean;
}

export interface Workspace {
  id: string;
  project_id: string;
  path: string;
  kind: "root" | "worktree";
  branch: string | null;
  head: string | null;
  is_main: boolean;
  locked: boolean;
  prunable: boolean;
}

/** Result of `DELETE /projects/{id}/worktrees/{workspace_id}` (a refusal is an error instead). */
export interface WorktreeRemoval {
  removed: boolean;
  /** The worktree had already been removed (a repeated request). */
  already_removed: boolean;
  /** Git unregistered the worktree but this folder is still on disk (in use or not empty). */
  leftover_path: string | null;
}

export interface Environment {
  id: string;
  kind: EnvironmentKind;
  label: string;
  location: Location;
  detail: string;
  available: boolean;
  role: EnvironmentRole;
}

export interface SshHost {
  id: string;
  name: string;
  host: string;
  port: number;
  user: string | null;
  identity_file: string | null;
  remote_shell: ShellFamily;
  role: EnvironmentRole;
}

export interface Terminal {
  id: string;
  title: string;
  environment: Environment;
  workspace_id: string | null;
  cwd: string | null;
  status: "running" | "exited";
  exit_code: number | null;
  /** ISO 8601 timestamp. */
  created_at: string;
  controller: Controller;
  agent_command: string | null;
  /**
   * Test SSDs (device path strings) the user designated for this terminal. Only `test`
   * environments have them; the server clears the list on reconnect, exit, container hop and
   * role change. Dangerous agent commands on these devices run without asking in "allow all" mode.
   */
  test_devices: string[];
  /**
   * Version of `test_devices`; rises on every change, clear and role change. The designation PUT
   * sends the version it saw and gets 409 `test_devices_changed` if the server moved on.
   */
  test_devices_version: number;
}

export interface Artifact {
  id: string;
  project_id: string;
  name: string;
  path: string;
  environment_id: string;
  args: string[];
  cwd: string | null;
  description: string | null;
}

export interface ExecResult {
  exit_code: number | null;
  stdout: string;
  stderr: string;
  duration_ms: number;
  timed_out: boolean;
  truncated: boolean;
}

export interface Bootstrap {
  user: { name: string };
  host: { os: string; hostname: string };
  version: string;
  /** Unimplemented features are `false`. */
  features: { freeze_dry: boolean; vm: boolean; sds_cli: boolean; codex: boolean };
}

export interface AgentProvider {
  id: string;
  label: string;
  kind: string;
  available: boolean;
  /** Why it is unavailable (present only when `available` is false). */
  reason?: string | null;
}

/** `GET /api/studio/agent/providers`. */
export interface AgentProviderCatalog {
  providers: AgentProvider[];
  /** Absolute path of the `providers.yaml` the user edits. */
  config_path: string;
  /** Why the whole file could not be read (the list then holds what could be recovered). */
  error?: string | null;
}

// ---- Request bodies -------------------------------------------------------------------------

export interface CreateProjectInput {
  path: string;
  name?: string;
}

export interface CreateWorktreeInput {
  branch: string;
  new_branch: boolean;
  base?: string;
  path?: string;
}

export type SshHostInput = Omit<SshHost, "id">;

/**
 * A `Host` entry of `~/.ssh/config` (`GET /ssh-hosts/discovered`, `DiscoveredSshHost` in
 * `services/environments.py`). `host` is the alias, so registering it keeps the config's options
 * (ProxyJump, ...); `hostname` is the config's `HostName`, for display.
 */
export interface DiscoveredSshHost {
  name: string;
  host: string;
  hostname?: string | null;
  port: number;
  user?: string | null;
  identity_file?: string | null;
}

export interface CreateTerminalInput {
  environment_id: string;
  workspace_id?: string;
  /**
   * Start directory as a Windows path; the server converts it for WSL / Git Bash and ignores it
   * for SSH. Not derived from `workspace_id`, so callers pass the workspace path.
   */
  cwd?: string;
  title?: string;
  cols?: number;
  rows?: number;
}

export interface TakeoverInput {
  /** Also interrupt the agent's running command (Ctrl+C). */
  interrupt: boolean;
}

export type ArtifactInput = Omit<Artifact, "id" | "project_id">;

export type ArtifactRunMode = "terminal" | "capture";

/** Body of `POST /projects/{id}/artifacts/{artifact_id}/run`. `args` are appended to `Artifact.args`. */
export interface ArtifactRunInput {
  args?: string[];
  mode: ArtifactRunMode;
  terminal_id?: string;
  /**
   * A workspace of the artifact's project (422 otherwise). A new terminal is filed under it, and
   * it is the default cwd and the base of project-relative artifact paths. Default: root workspace.
   */
  workspace_id?: string;
  timeout?: number;
}

export interface ArtifactTerminalRun {
  terminal_id: string;
}

export interface ExecInput {
  environment_id: string;
  command: string;
  cwd?: string;
  timeout?: number;
}

// ---- WebSocket messages (§4.3) --------------------------------------------------------------

export type TerminalClientMessage =
  | { type: "input"; data: string }
  | { type: "resize"; cols: number; rows: number };

export type TerminalServerMessage =
  | { type: "output"; data: string }
  | { type: "state"; terminal: Terminal }
  | { type: "input_rejected"; reason: string };

export const STUDIO_EVENT_TYPES = [
  "projects_changed",
  "terminals_changed",
  "artifacts_changed",
  "environments_changed",
  "test_devices_cleared",
] as const;

export type StudioEventType = (typeof STUDIO_EVENT_TYPES)[number];

/** Why the server cleared a terminal's test devices without the user asking. */
export type TestDevicesClearedReason = "container_hop" | "remote_hop" | "exited" | "role_changed";

/** `/api/studio/events` message. Extra fields (e.g. ids) may accompany the type. */
export interface StudioEvent {
  type: StudioEventType;
  [key: string]: unknown;
}
