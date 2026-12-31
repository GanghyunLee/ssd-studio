/**
 * SSD Studio wire types. Mirrors `src/ssd_studio/models.py` and docs/architecture.md §3.3, §4.
 * Field names stay snake_case, exactly as the backend sends them.
 */

export interface UpdateStatus {
  current_version: string;
  update: {
    version: string;
    release_url: string;
    asset_name: string | null;
    can_prepare: boolean;
    notice?: string | null;
  } | null;
}

export interface PreparedUpdate {
  executable: string;
}

export interface LocalUpdateStatus {
  can_restart: boolean;
  prepared: (PreparedUpdate & { version: string }) | null;
  failure: { reason: string; log_path: string } | null;
}

export type EnvironmentKind = "powershell" | "cmd" | "gitbash" | "wsl" | "ssh" | "bash";
/** Execution target. Drives the colour/icon of every environment badge. */
export type Location = "local" | "wsl" | "remote";
export type ShellFamily = "posix" | "powershell" | "cmd";
export type Controller = "none" | "user" | "agent";
/**
 * What the user said the machine is for: `dev` (development PC) or `test` (a PC with real test
 * SSDs). Studio never guesses it; only `test` terminals can have designated test devices.
 */

export type PathApp = "explorer" | "vscode";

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
  checkout_available?: boolean | null;
  checkout_root_id?: string | null;
  path_revision?: number;
}

export interface WorkspaceFileEntry {
  name: string;
  path: string;
  kind: "directory" | "file" | "unsupported";
}

export interface WorkspaceFileList {
  entries: WorkspaceFileEntry[];
  truncated: boolean;
}

export type WorkspaceFileGitStatus = "untracked" | "added" | "modified" | "renamed" | "deleted" | "conflict";

export interface WorkspaceFileChange {
  path: string;
  status: WorkspaceFileGitStatus;
}

export interface WorkspaceTextFile {
  path: string;
  text: string;
  /** Identifies the on-disk bytes this text was read from. */
  version: string;
}

export interface DiffLine {
  kind: "add" | "delete" | "context" | "hunk";
  old_line: number | null;
  new_line: number | null;
  text: string;
}

export interface ChangeFile {
  path: string;
  status: "added" | "modified" | "deleted";
  reason: string | null;
  lines: DiffLine[];
}

export interface CreateReviewCommentInput {
  path: string;
  side: "add" | "delete";
  line: number;
  text: string;
  context: string;
  body: string;
}

export interface ReviewComment extends CreateReviewCommentInput {
  id: string;
  stale: boolean;
}

export interface WorkspaceChanges {
  head: string | null;
  files: ChangeFile[];
  comments: ReviewComment[];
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
  connection_version?: string | null;
  shared_login?: boolean;
  openssh_only?: boolean;
}

export interface SshHost {
  password_saved?: boolean;
  id: string;
  name: string;
  host: string;
  port: number;
  user: string | null;
  identity_file: string | null;
  remote_shell: ShellFamily;
  shared_login?: boolean;
  openssh_only?: boolean;
}

export interface ArtifactDeployment {
  source_workspace_id: string;
  source_path: string;
  target_environment: Environment;
  target_path: string;
  sha256: string | null;
  transfer: "failed" | "verified";
  execution: "not_started" | "starting" | "running" | "finished" | "unknown";
  exit_code: number | null;
  error: string | null;
}

export interface ArtifactDeployInput extends ArtifactRunInput {
  workspace_id: string;
  environment_id: string;
  connection_version?: string;
  path: string;
}

export interface ArtifactDeployResult {
  deployment: ArtifactDeployment;
  terminal: Terminal | null;
}

export interface ShellCommand {
  source: "user" | "agent" | "artifact";
  status: "running" | "completed" | "cancelled" | "timed_out" | "shell_exited" | "unknown";
  exit_code: number | null;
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
  sudo_prompt?: boolean;
  /** Device paths the user allowed for this shell. */
  test_devices: string[];
  /**
   * Version of the allowed paths and inventory check. The designation PUT
   * sends the version it saw and gets 409 `test_devices_changed` if the server moved on.
   */
  test_devices_version: number;
  disk_allowlist_enabled: boolean;
  require_disk_inventory: boolean;
  host_changed?: boolean;
  ssh_start_error?: string | null;
  ssh_password_attempt?: number | null;
  ssh_password_can_save?: boolean;
  /** Artifact terminals have a fixed initial command and cannot designate test devices. */
  artifact_id: string | null;
  /** Guest serial terminals have no shell or agent integration. */
  vm_id?: string | null;
  /** The command line an artifact terminal runs. */
  command: string | null;
  deployment?: ArtifactDeployment | null;
  shell_command?: ShellCommand | null;
  artifact_run?: (ShellCommand & { id: string }) | null;
  artifact_rerun?: "same_tab" | "new_tab" | null;
  artifact_ready?: boolean;
  state_version?: number;
}

export interface SsdCommand {
  state?: number | null;
  opcode: number;
  nsid: number;
  cdw: [number, number, number, number, number, number];
  offset: number;
  length: number;
  payload: string;
}

export interface SsdRule extends SsdCommand {
  smart_base?: string;
  next_state?: number | null;
  result?: number;
  status: number;
  data: string;
  source?: "defined" | "captured";
}

export interface SsdObservation {
  opcode: number;
  nsid: number;
  cdw: number[];
  status: number;
  result: number;
  count: number;
}

export interface SsdCollection {
  preserved: number;
  rules: SsdRule[];
  observations: SsdObservation[];
  reads: number;
  writes: number;
  other_io: number;
  skipped: number;
  captured: number;
}

export interface SsdCollectorSession {
  oversize_count?: number;
  max_payload_bytes?: number;
  bdf: string;
  session_id: string;
  stopped: boolean;
  include_vendor: boolean;
}

export interface SsdCaptureTarget {
  environment_id: string;
  connection_version: string;
}

export interface SsdTraceEntry {
  length?: number;
  sqe: string;
  cqe: string;
  buffer: string;
}

export interface SsdProfileRef {
  id: string;
  name: string;
  revision: string;
}

export interface SsdProfileSummary extends SsdProfileRef {
  rule_count: number;
  captured_count: number;
}

export interface SsdProfile extends SsdProfileRef {
  serial?: string | null;
  rules: SsdRule[];
}

export interface SsdReplay {
  next_state?: number;
  result?: number;
  action: "respond" | "emulate" | "abort";
  status: number | null;
  data: string;
  source: "defined" | "captured" | null;
}

export interface SsdDevice {
  id: string;
  path: string;
  model: string;
  serial: string;
}

export interface VmTarget {
  id: string;
  label: string;
  target_version: string | null;
  platform: "linux" | "windows";
}

export type VmGuest = "linux" | "windows-server-2025" | "windows-10" | "windows-11";

export interface VmMachineSettings {
  name: string;
  iso: string | null;
  boot: "iso" | "disk";
  memory_mb: number;
  cpus: number;
  force_tcg?: boolean;
}

export interface VmMachineInput extends VmMachineSettings {
  disk_gb: number;
  guest: VmGuest;
}

export interface VmMachine extends VmMachineInput {
  nvme_evidence?: string;
  nvme_blocked_reason?: string;
  machine_id: string;
  force_tcg: boolean;
}

export type VmPowerAction =
  | { action: "shutdown" | "eject" }
  | { action: "reset" | "force"; confirmed: true };

export interface VmIsoUpload {
  name: string;
  sha256: string;
}

export interface VmPhysicalDisk {
  controllers?: { id: string; path: string }[];
  alternate_paths?: { id: string; path: string }[];
  id: string;
  path: string;
  model: string;
  serial: string;
  size: number;
  blocked_reason?: string | null;
}

export interface VmPhysicalDisks {
  disks: VmPhysicalDisk[];
  unmapped_controllers?: { path: string; model: string; serial: string; blocked_reason: string }[];
}

export interface VmNvmeController {
  subsysnqn?: string;
  cntlid?: number;
  controller?: string | null;
  id: string;
  bdf: string;
  vendor: string;
  device: string;
  model: string;
  serial: string;
  driver: string;
  group: string;
  namespaces: { name: string; nsid?: number | null; size: number }[];
  blocked_reason?: string | null;
}

export interface VmRun {
  ssd_profile?: SsdProfileRef | null;
  nvme_controller?: VmNvmeController | null;
  nvme_controllers?: VmNvmeController[];
  nvme_recovery?: "restoring" | "failed" | null;
  vm_id: string | null;
  state: "running" | "unknown";
  machine_id: string | null;
  image: string | null;
  iso: string | null;
  physical_disk?: VmPhysicalDisk | null;
  physical_disks?: VmPhysicalDisk[];
  accelerator: "kvm" | "whpx" | "tcg" | null;
  graphics: boolean;
  serial: boolean;
  legacy?: boolean;
  message: string;
}

export interface VmStatus {
  freeze_dry?: boolean;
  windows11?: { blocked_reason: string | null; release?: string | null; cpu?: string | null } | null;
  instances?: VmRun[];
  started_vm_id?: string | null;
  host_accelerator?: VmRun["accelerator"];
  host_graphics?: boolean;
  environment_id: string;
  state: "running" | "stopped" | "unknown";
  vm_id: string | null;
  machine_id: string | null;
  image: string | null;
  iso: string | null;
  physical_disk?: VmPhysicalDisk | null;
  physical_disks?: VmPhysicalDisk[];
  images: string[];
  machines: VmMachine[];
  isos: string[];
  qemu: boolean;
  qemu_version: string | null;
  qemu_img: boolean;
  kvm: boolean;
  whpx: boolean;
  tcg: boolean;
  graphics: boolean;
  free_bytes: number;
  accelerator: "kvm" | "whpx" | "tcg" | null;
  message: string;
  error_code?: string | null;
}

/**
 * `program`: an executable `path` plus default `args`. `command`: a command line in the
 * environment's shell syntax, used as is (architecture.md §9.1).
 */
export type ArtifactKind = "program" | "command";

export interface Artifact {
  id: string;
  project_id: string;
  name: string;
  kind: ArtifactKind;
  /** `program` only (null for `command`). */
  path: string | null;
  /** `command` only (null for `program`). May hold several lines (not in cmd environments). */
  command: string | null;
  environment_id: string;
  /** `program` only (empty for `command`). */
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

// ---- Disk inventory (§3.3, §5.4) ------------------------------------------------------------

/** `GET /environments/{id}/disks`, cached per `machine`; `version` rises on every query. */
export interface DiskInventory {
  environment_id: string;
  machine: string;
  platform: "linux" | "windows" | null;
  version: number;
  fetched_at: string | null;
  disks: Disk[];
  stacked: StackedDevice[];
  warnings: string[];
  error: string | null;
  note: string | null;
  /** With `error`: the last successful list, still used for system-disk detection. */
  last_good?: DiskInventory | null;
  /** Dashboard only. Previous successful version of this machine, without nested history. */
  previous_success?: DiskInventory | null;
}

export interface Disk {
  /** Linux "/dev/<kname>", Windows "\\.\PhysicalDriveN". */
  path: string;
  number: number | null;
  model: string | null;
  serial: string | null;
  wwn: string | null;
  /** Bytes. */
  size: number | null;
  bus: string | null;
  by_id: string[];
  aliases: string[];
  gitbash_path: string | null;
  partitions: DiskPartition[];
  nvme: NvmeInfo | null;
  system: boolean;
  system_reasons: string[];
}

export interface DiskPartition {
  path: string;
  number: number | null;
  size: number | null;
  fstype: string | null;
  mountpoints: string[];
  drive_letter: string | null;
  aliases: string[];
  gitbash_path: string | null;
}

export interface NvmeInfo {
  subsystem: string | null;
  subsysnqn: string | null;
  controllers: NvmeController[];
}

export interface NvmeController {
  path: string;
  model: string | null;
  serial: string | null;
  firmware: string | null;
  transport: string | null;
}

/** Linux dm / md device (LVM, dm-crypt, md RAID, multipath). */
export interface StackedDevice {
  path: string;
  kname_path: string;
  type: string;
  parents: string[];
  aliases: string[];
  mountpoints: string[];
}

export interface Bootstrap {
  user: { name: string };
  host: { os: string; hostname: string };
  version: string;
  /** Unimplemented features are `false`. */
  features: { freeze_dry: boolean; vm: boolean; sds_cli: boolean; codex: boolean };
  /**
   * Local environment id each Claude shell tool runs in on the Studio server's machine (e.g.
   * Windows `{Bash: "gitbash", PowerShell: "powershell"}`). Read-only; used to pin agent shell
   * commands as artifacts (architecture.md §9.4).
   */
  claude_shell_environments: { Bash: string; PowerShell: string };
}

export interface AgentProvider {
  id: string;
  label: string;
  kind: string;
  available: boolean;
  /** Why it is unavailable (present only when `available` is false). */
  reason?: string | null;
  /**
   * A Local LLM managed from Settings (`<data>/local-llms/<id>.yaml`), editable through
   * `/agent/local-llms/{local_llm_id}`. `false` for `providers.yaml` entries (read-only here).
   */
  managed?: boolean;
  /**
   * Id for `/agent/local-llms/{id}` (managed entries whose file name is a valid id). Equals `id`
   * except for error entries (a file whose id clashes with another provider is listed as
   * `managed-N`).
   */
  local_llm_id?: string | null;
}

/** `GET /api/studio/agent/providers`. */
export interface AgentProviderCatalog {
  auto_delegate?: boolean;
  providers: AgentProvider[];
  /** Absolute path of the `providers.yaml` the user edits. */
  config_path: string;
  /** Why the whole file could not be read (the list then holds what could be recovered). */
  error?: string | null;
}

export interface ModelEdit {
  id: string;
  label: string;
  added: boolean;
}

export type ProviderModels = import("@agent-loom/chat-ui").RuntimeInfo & {
  models: ModelEdit[];
  revision: string;
  isolated_available: boolean;
  previous_mounts?: string[];
  previous_mount_projects?: Record<string, string>;
};

export interface GatewayBudget {
  used_usd: number;
  limit_usd: number;
  used_percent: number;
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

/** agent-loom Local LLM endpoint `server_type`; `openai` is any other OpenAI-compatible server. */
export type LocalLLMServerType = "ollama" | "llama.cpp" | "openai";

/**
 * `POST /agent/local-llms`: the server writes a commented agent-loom Local LLM YAML. The first
 * model is the default; `context_window` applies to every model; `api_key_env` is a variable
 * name, never a key. Without `id` the server derives one from `label`.
 */
export interface LocalLLMInput {
  label: string;
  id?: string | null;
  server_type: LocalLLMServerType;
  base_url: string;
  models: string[];
  context_window?: number | null;
  api_key_env?: string | null;
}

/** A managed Local LLM file (`<data>/local-llms/<id>.yaml`) as raw YAML text. */
export interface LocalLLMFile {
  id: string;
  /** Absolute path on the Studio server. */
  path: string;
  text: string;
}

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
  connection_version?: string;
  workspace_id?: string;
  /**
   * Start directory as a Windows path; the server converts it for WSL / Git Bash and ignores it
   * for SSH. Not derived from `workspace_id`, so callers pass the workspace path.
   */
  cwd?: string;
  title?: string;
  cols?: number;
  rows?: number;
  openssh?: boolean;
}

export interface TestDevicesInput {
  devices: string[];
  version: number;
  disks_version?: number;
  require_disk_inventory?: boolean;
  disk_allowlist_enabled?: boolean;
}

export interface TakeoverInput {
  /** Also interrupt the agent's running command (Ctrl+C). */
  interrupt: boolean;
}

/**
 * Body of `POST /projects/{id}/artifacts` and `PUT .../{artifact_id}`. Only the fields of `kind`
 * are sent: the server rejects `command` on a program and `path` / `args` on a command (422).
 */
export type ArtifactInput = {
  name: string;
  environment_id: string;
  cwd: string | null;
  description: string | null;
} & ({ kind: "program"; path: string; args: string[] } | { kind: "command"; command: string });

/**
 * Body of `POST /projects/{id}/artifacts/{artifact_id}/run`: runs the artifact in a new artifact
 * terminal. `workspace_id` (of the artifact's project, 422 otherwise) files the terminal under it
 * and is the default cwd and the base of relative paths; default: the root workspace.
 */
export interface ArtifactRunInput {
  workspace_id?: string;
  cols?: number;
  rows?: number;
}

export interface ExecInput {
  environment_id: string;
  command: string;
  cwd?: string;
  timeout?: number;
}

/** `POST /dialogs/folder` (architecture.md §4.2): a native folder picker on the server's (Windows) desktop. */
export interface FolderDialogInput {
  /** Folder to open in; ignored unless it is an existing absolute directory. */
  initial?: string;
}

export interface FolderDialogResult {
  /** Absolute path of the chosen folder; `null` when the user cancelled. */
  path: string | null;
}

// ---- WebSocket messages (§4.3) --------------------------------------------------------------

export type TerminalClientMessage =
  | { type: "input"; data: string }
  | { type: "ssh_password"; attempt: number; data: string; remember?: boolean }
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
  // `{machine}`: that machine's disk list was queried again (reload it without `refresh`).
  "disks_changed",
] as const;

export type StudioEventType = (typeof STUDIO_EVENT_TYPES)[number];

/** Why the server cleared a terminal's test devices without the user asking. */
export type TestDevicesClearedReason =
  | "container_hop"
  | "remote_hop"
  | "exited"
  | "device_changed"
  | "disk_in_use"
  | "host_changed";

/** `/api/studio/events` message. Extra fields (e.g. ids) may accompany the type. */
export interface StudioEvent {
  type: StudioEventType;
  [key: string]: unknown;
}
