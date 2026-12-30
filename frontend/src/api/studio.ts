import { API_ERROR_CODES, ApiError, queryString, type HttpClient, type UploadOptions } from "./http";
import { websocketUrl } from "./socket";
import type { GitAction, GitDiff, GitDiffQuery, GitRepository, GitStatus } from "./git";
import type {
  AgentProviderCatalog,
  ModelEdit,
  ProviderModels,
  Artifact,
  ArtifactDeployInput,
  ArtifactDeployResult,
  ArtifactInput,
  ArtifactRunInput,
  Bootstrap,
  CreateProjectInput,
  CreateReviewCommentInput,
  CreateTerminalInput,
  CreateWorktreeInput,
  DiscoveredSshHost,
  DiskInventory,
  Environment,
  ExecInput,
  ExecResult,
  FolderDialogInput,
  FolderDialogResult,
  GatewayBudget,
  LocalUpdateStatus,
  LocalLLMFile,
  LocalLLMInput,
  PreparedUpdate,
  PathApp,
  Project,
  ReviewComment,
  SsdCaptureTarget,
  SsdCollection,
  SsdCollectorSession,
  SsdCommand,
  SsdDevice,
  SsdProfile,
  SsdProfileSummary,
  SsdReplay,
  SsdRule,
  SsdTraceEntry,
  SshHost,
  SshHostInput,
  TakeoverInput,
  TestDevicesInput,
  Terminal,
  UpdateStatus,
  VmIsoUpload,
  VmMachineInput,
  VmMachineSettings,
  VmNvmeController,
  VmPhysicalDisks,
  VmPowerAction,
  VmStatus,
  VmTarget,
  Workspace,
  WorkspaceChanges,
  WorkspaceFileChange,
  WorkspaceFileList,
  WorkspaceTextFile,
  WorktreeRemoval,
} from "./types";

/** Base path of the REST API (architecture.md §4.2). */
export const STUDIO_API_BASE = "/api/studio";

const seg = encodeURIComponent;

export interface ExcelBook {
  id: string;
  name: string;
}

export interface ExcelSheetPick {
  catalog_id: string;
  sheet: string;
  header_id: string | null;
  columns: string[] | null;
}

export interface ExcelResult {
  source_sheets?: string[] | null;
  target_sheet?: string | null;
  id: string;
  book_id: string;
  sheet: string | null;
  columns: string[];
  rows: (string | number | boolean | null)[][];
  total: number;
  offset?: number;
  page_size?: number | null;
  chart: "bar" | "line" | null;
  column_addresses?: (string | null)[];
  header_row?: number | null;
  selection?: string | null;
  document_title?: string | null;
  query_description?: string;
}

export type ExcelResultRecord = ExcelResult & {
  can_reference?: boolean;
  filter_action?: "filter" | "clear_filter" | null;
  filter_description?: string;
};

export interface ExcelUndoInfo {
  undo_id: string;
  book_id: string;
  sheet: string;
  action: "filter" | "clear_filter" | "chart";
  result_id: string;
}

interface ExcelUndoStatus {
  undo: ExcelUndoInfo | null;
}

export type DbEngine = "mysql" | "oracle";

export interface DbFavorite {
  id: string;
  name: string;
  folder: string;
  sql: string;
}

export interface DbTabSnapshot {
  sql: string[];
  selected: number;
}

export interface DbSource {
  tabs?: DbTabSnapshot;
  tab_generation?: number;
  id: string;
  credential_status: "saved" | "session" | "missing";
  oracle_scoped?: boolean;
  name: string;
  engine: DbEngine;
  tls: boolean;
}

export interface OracleSelection { owner: string; tables: string[] | null }

export interface DbSourceSettings extends Omit<DbSource, "id" | "credential_status" | "oracle_scoped" | "tabs" | "tab_generation"> {
  oracle_sid?: boolean;
  oracle_scope?: OracleSelection[];
  host: string;
  port: number;
  database: string;
  username: string;
}

export interface DbSourceInput extends DbSourceSettings {
  password: string;
}

export interface DbSourceEdit extends DbSourceSettings {
  password?: string;
}

export interface DbSchema {
  engine: DbEngine;
  tables: string[];
  table_comment: string | null;
  columns: { name: string; type: string; nullable: boolean | null; comment: string | null }[];
  truncated: boolean;
}

export interface DbColumns {
  engine: DbEngine;
  columns: { table: string; column: string; type: string; comment: string | null }[];
  truncated: boolean;
}

export interface DbKey {
  name: string;
  columns: string[];
  index_name: string | null;
}

export interface DbIndexes {
  engine: DbEngine;
  table: string;
  primary_key: DbKey | null;
  unique_keys: DbKey[];
  indexes: {
    name: string;
    unique: boolean | null;
    columns: { column: string; direction: "ASC" | "DESC" | null }[];
  }[];
  truncated: boolean;
}

export interface DbRelations {
  relations: { table: string; column: string; referenced_table: string; referenced_column: string }[];
  truncated: boolean;
}

export type DbParametersMap = Record<string, { type: "text" | "number" | "date"; value: string }>;

export interface DbDraft {
  id: string;
  source_id: string;
  sql: string;
  input_sql?: string;
  parameters?: DbParametersMap;
  export_format?: DbExportStatus["format"];
}

export interface DbExportStatus {
  id: string;
  source_id: string;
  format: "csv" | "jsonl";
  state: "running" | "cancelling" | "cancelled" | "completed" | "failed";
  rows: number;
  bytes: number;
  path: string | null;
  error: string | null;
}

export interface DbGrid {
  columns: string[];
  rows: (string | null)[][];
  truncated: boolean;
}

export interface DbResult extends DbGrid {
  plan?: DbGrid | null;
  plan_error?: string | null;
}

function vmTargetInput(target: VmTarget) {
  return { environment_id: target.id, target_version: target.target_version };
}

export function vmGraphicsUrl(target: VmTarget, vmId: string): string {
  const query = queryString({ ...vmTargetInput(target), vm_id: vmId });
  return websocketUrl(`${STUDIO_API_BASE}/vms/graphics${query}`);
}

/** Only the workspace image endpoint receives paths from model output. */
export function workspaceImageUrl(workspace: Workspace, source: string): string | null {
  const root = workspace.path.replaceAll("\\", "/").replace(/\/?$/, "/");
  let path = source.replaceAll("\\", "/").replace(/^\.\//, "");
  if (/^\/[a-z]:\//i.test(path)) path = path.slice(1);
  const prefix = path.slice(0, root.length);
  const inWorkspace = /^[a-z]:/i.test(root)
    ? prefix.toLowerCase() === root.toLowerCase()
    : prefix === root;
  if (inWorkspace) path = path.slice(root.length);
  if (path.includes(":") || !/\.(png|jpe?g|webp|gif)$/i.test(path) ||
      path.split("/").some((part) => !part || part === "." || part === ".." || part.toLowerCase() === ".git")) {
    return null;
  }
  const base = STUDIO_API_BASE + "/projects/" + seg(workspace.project_id) + "/workspaces/" + seg(workspace.id);
  return base + "/image" + queryString({ path });
}

/** Typed client for every `/api/studio` route. */
export function createStudioApi(http: HttpClient) {
  const projectPath = (projectId: string) => `/projects/${seg(projectId)}`;
  const workspacePath = (projectId: string, workspaceId: string) =>
    `${projectPath(projectId)}/workspaces/${seg(workspaceId)}`;
  const changesPath = (projectId: string, workspaceId: string) => `${workspacePath(projectId, workspaceId)}/changes`;
  const artifactPath = (projectId: string, artifactId: string) =>
    `${projectPath(projectId)}/artifacts/${seg(artifactId)}`;
  const terminalPath = (terminalId: string) => `/terminals/${seg(terminalId)}`;
  const profilePath = (id: string) => `/ssd-profiles/${seg(id)}`;

  return {
    openEdgeWindow: (url: string) => http.post<void>("/preview/edge", { url }),
    gitRepositories: (ws: Workspace, signal: AbortSignal) =>
      http.get<GitRepository[]>(`${workspacePath(ws.project_id, ws.id)}/git/repositories`, { signal }),
    gitStatus: (ws: Workspace, repo: string[], limit: number, signal: AbortSignal) =>
      http.post<GitStatus>(`${workspacePath(ws.project_id, ws.id)}/git/status`, { repo, limit }, { signal }),
    gitDiff: (ws: Workspace, repo: string[], selection: GitDiffQuery, signal: AbortSignal) =>
      http.post<GitDiff>(`${workspacePath(ws.project_id, ws.id)}/git/diff`, { repo, ...selection }, { signal }),
    gitAction: (ws: Workspace, repo: string[], version: string, action: GitAction, target: string, value: string) =>
      http.post<{ output: string }>(`${workspacePath(ws.project_id, ws.id)}/git/action`, { repo, version, action, target, value }),
    bootstrap: (signal?: AbortSignal) => http.get<Bootstrap>("/bootstrap", { signal }),
    cliTokenStatus: (signal?: AbortSignal) => http.get<{ active: boolean; port: number }>("/cli-token", { signal }),
    issueCliToken: () => http.post<{ token: string; port: number }>("/cli-token", {}),
    revokeCliToken: () => http.delete("/cli-token"),
    checkForUpdate: (signal?: AbortSignal) => http.get<UpdateStatus>("/updates", { signal }),
    localUpdate: (signal?: AbortSignal) => http.get<LocalUpdateStatus>("/updates/local", { signal }),
    prepareUpdate: (version: string) => http.post<PreparedUpdate>("/updates/prepare", { version }),
    applyUpdate: (version: string, confirmStop: boolean) =>
      http.post<null>("/updates/apply", { version, confirm_stop: confirmStop }),

    listExcelBooks: (signal?: AbortSignal) => http.get<ExcelBook[]>("/excel/books", { signal }),
    applyExcelScope: (book_id: string, sheets: ExcelSheetPick[], signal: AbortSignal) =>
      http.post<{ book_id: string; scope_id: string }>("/excel/scopes", { book_id, sheets }, { signal }),
    getExcelResult: (id: string, signal?: AbortSignal) =>
      http.get<ExcelResultRecord>(`/excel/results/${seg(id)}`, { signal }),
    getExcelPage: (id: string, offset: number, limit: number, signal: AbortSignal) =>
      http.get<ExcelResultRecord>(`/excel/results/${seg(id)}`, { query: { offset, limit }, signal }),
    inspectExcelBook: (bookId: string, options: { sheet?: string; headerRow?: number; headerIndex?: number; selectionId?: string; signal?: AbortSignal } = {}) =>
      http.post<ExcelResultRecord>("/excel/inspect", {
        book_id: bookId,
        ...(options.sheet !== undefined && { sheet: options.sheet, header_row: options.headerRow,
          header_index: options.headerIndex, selection_id: options.selectionId }),
      }, { signal: options.signal }),
    inspectExcelSelection: (bookId: string, headerIndex: number, signal: AbortSignal) =>
      http.post<ExcelResultRecord>("/excel/selection", { book_id: bookId, header_index: headerIndex }, { signal }),
    insertExcelChart: (bookId: string, resultId: string) =>
      http.post<{ inserted: true } & ExcelUndoStatus>("/excel/insert", { book_id: bookId, result_id: resultId }),
    applyExcelFilter: (bookId: string, resultId: string) =>
      http.post<{ applied: true } & ExcelUndoStatus>("/excel/filter", { book_id: bookId, result_id: resultId }),
    autoApplyExcelChange: (bookId: string, resultId: string, sessionId: string, runId: string) =>
      http.post<{ undo: ExcelUndoInfo }>("/excel/auto-apply", {
        book_id: bookId, result_id: resultId, session_id: sessionId, run_id: runId,
      }),
    getExcelUndo: (bookId: string, signal?: AbortSignal) =>
      http.get<ExcelUndoStatus>("/excel/undo", { query: { book_id: bookId }, signal }),
    undoExcelChange: (bookId: string, undoId: string) =>
      http.post<ExcelUndoStatus>("/excel/undo", { book_id: bookId, undo_id: undoId }),

    listDbSources: (signal?: AbortSignal) => http.get<DbSource[]>("/db/sources", { signal }),
    dbCatalog: (source_id: string, owner: string | undefined, search: string, table_search: string, offset: number, signal: AbortSignal) =>
      http.post<{ names: string[]; truncated: boolean; own_schema?: boolean }>("/db/catalog", { source_id, owner, search, table_search, offset }, { signal }),
    testDbSource: (input: DbSourceInput) => http.post<{ ok: true }>("/db/test", input),
    createDbSource: (input: DbSourceInput) => http.post<DbSource>("/db/sources", input),
    getDbSourceSettings: (id: string, signal?: AbortSignal) =>
      http.get<DbSourceSettings>(`/db/sources/${seg(id)}`, { signal }),
    testDbSourceEdit: (id: string, input: DbSourceEdit) =>
      http.post<{ ok: true }>(`/db/sources/${seg(id)}/test`, input),
    updateDbSource: (id: string, input: DbSourceEdit) =>
      http.put<DbSource>(`/db/sources/${seg(id)}`, input),
    deleteDbSource: (id: string) => http.delete(`/db/sources/${seg(id)}`),
    listDbFavorites: (id: string, signal?: AbortSignal) =>
      http.get<DbFavorite[]>(`/db/sources/${seg(id)}/favorites`, { signal }),
    addDbFavorite: (id: string, input: Omit<DbFavorite, "id">) =>
      http.post<DbFavorite>(`/db/sources/${seg(id)}/favorites`, input),
    editDbFavorite: (id: string, favoriteId: string, input: Omit<DbFavorite, "id">) =>
      http.put<DbFavorite>(`/db/sources/${seg(id)}/favorites/${seg(favoriteId)}`, input),
    deleteDbFavorite: (id: string, favoriteId: string) =>
      http.delete(`/db/sources/${seg(id)}/favorites/${seg(favoriteId)}`),
    inspectDbSchema: (sourceId: string, table?: string, signal?: AbortSignal, search?: string) =>
      http.post<DbSchema>("/db/schema", { source_id: sourceId, table, search }, { signal }),
    searchDbColumns: (sourceId: string, search: string, signal?: AbortSignal) =>
      http.post<DbColumns>("/db/columns", { source_id: sourceId, search }, { signal }),
    inspectDbIndexes: (sourceId: string, table: string, signal?: AbortSignal) =>
      http.post<DbIndexes>("/db/indexes", { source_id: sourceId, table }, { signal }),
    createDbPreview: (sourceId: string, table: string, signal?: AbortSignal) =>
      http.post<DbDraft>("/db/preview", { source_id: sourceId, table }, { signal }),
    inspectDbRelations: (sourceId: string, signal?: AbortSignal) =>
      http.post<DbRelations>("/db/relations", { source_id: sourceId }, { signal }),
    createDbDraft: (sourceId: string, sql: string, signal?: AbortSignal, parameters?: DbParametersMap) =>
      http.post<DbDraft>("/db/drafts", { source_id: sourceId, sql, parameters }, { signal }),
    getDbDraft: (id: string, signal?: AbortSignal) => http.get<DbDraft>(`/db/drafts/${seg(id)}`, { signal }),
    createDbExportDraft: (sourceId: string, sql: string, signal?: AbortSignal, parameters?: DbParametersMap) =>
      http.post<DbDraft>("/db/export-drafts", { source_id: sourceId, sql, parameters }, { signal }),
    startDbExport: (sourceId: string, draftId: string, format: DbExportStatus["format"], folder: string) =>
      http.post<DbExportStatus>("/db/exports", { source_id: sourceId, draft_id: draftId, confirmed: true, format, folder }),
    getDbExport: (sourceId: string, signal?: AbortSignal) =>
      http.get<DbExportStatus | null>(`/db/sources/${seg(sourceId)}/export`, { signal }),
    cancelDbExport: (id: string) => http.post<DbExportStatus>(`/db/exports/${seg(id)}/cancel`, {}),
    openDbExport: (id: string, app: "default" | "explorer") =>
      http.post<void>(`/db/exports/${seg(id)}/open`, { app }),
    saveDbTabs: (id: string, tabs: DbTabSnapshot | null, generation: number | null) =>
      http.put<{ generation: number }>(`/db/sources/${seg(id)}/tabs`, { tabs, generation }),
    cancelDbQuery: (sourceId: string, draftId: string) =>
      http.post<void>(`/db/execute/${seg(draftId)}/cancel`, { source_id: sourceId }),
    executeDbDraft: (sourceId: string, draftId: string, includePlan = false) =>
      http.post<DbResult>("/db/execute", {
        source_id: sourceId, draft_id: draftId, confirmed: true, ...(includePlan && { include_plan: true }),
      }),

    // Projects and workspaces
    listProjects: (signal?: AbortSignal) => http.get<Project[]>("/projects", { signal }),
    createProject: (input: CreateProjectInput) => http.post<Project>("/projects", input),
    renameProject: (projectId: string, name: string) =>
      http.patch<Project>(projectPath(projectId), { name }),
    /** Unregisters the project. Files on disk are not touched. */
    deleteProject: (projectId: string) => http.delete(projectPath(projectId)),
    openProjectPath: (projectId: string, app: PathApp) =>
      http.post<void>(`${projectPath(projectId)}/open`, { app }),
    listWorkspaces: async (projectId: string, signal?: AbortSignal, verifyCheckout?: string, discovery: boolean | string = false) => {
      const entries = await http.get<Workspace[]>(`${projectPath(projectId)}/workspaces`, {
        signal, query: verifyCheckout ? { verify_checkout: verifyCheckout } : discovery ? { discovery: true, discover_checkout: typeof discovery === "string" ? discovery : undefined } : undefined,
      });
      if (!Array.isArray(entries) || entries.some((entry: Workspace) =>
        !entry || typeof entry.id !== "string" || !entry.id || entry.project_id !== projectId ||
        typeof entry.path !== "string" || !entry.path || (entry.kind !== "root" && entry.kind !== "worktree") ||
        (entry.branch !== null && typeof entry.branch !== "string") || (entry.head !== null && typeof entry.head !== "string") ||
        typeof entry.is_main !== "boolean" || typeof entry.locked !== "boolean" ||
        (entry.checkout_root_id != null && (typeof entry.checkout_root_id !== "string" || !entry.checkout_root_id ||
          !Number.isSafeInteger(entry.path_revision) || (entry.path_revision ?? 0) < (verifyCheckout || typeof discovery === "string" ? 0 : 1))) ||
        typeof entry.prunable !== "boolean" || (entry.checkout_available != null && typeof entry.checkout_available !== "boolean")
      )) {
        throw new ApiError(API_ERROR_CODES.invalidResponse, "워크트리 목록 응답을 해석할 수 없습니다.", 200);
      }
      return entries;
    },
    worktreeTarget: (body: {
      dev: boolean; project_id: string; workspace_id: string; provider_id: string; session_id: string; run_id: string;
    }) => http.post<{ target_id: string; branch: string | null; fresh: boolean }>("/agent/worktree-target", body,
      { signal: AbortSignal.timeout(180_000) }),
    continueInWorktree: async (body: {
      dev: boolean; project_id: string; workspace_id: string; target_id: string;
      provider_id: string; session_id: string; run_id: string; branch: string | null;
    }) => {
      const result = await http.post<{ session_id: string }>("/agent/worktree-session", body);
      if (typeof result?.session_id !== "string" || !result.session_id.trim()) {
        throw new ApiError(API_ERROR_CODES.invalidResponse, "이어갈 대화 ID를 확인할 수 없습니다.", 200);
      }
      return result;
    },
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

    // Workspace files
    openWorkspacePath: (projectId: string, workspaceId: string, path: string, app: PathApp) =>
      http.post<void>(`${workspacePath(projectId, workspaceId)}/open`, { app, path }),
    listWorkspaceFiles: (projectId: string, workspaceId: string, path: string, signal?: AbortSignal) =>
      http.get<WorkspaceFileList>(`${workspacePath(projectId, workspaceId)}/files`, { query: { path }, signal }),
    getWorkspaceFileStatus: (projectId: string, workspaceId: string, signal?: AbortSignal) =>
      http.get<WorkspaceFileChange[]>(`${workspacePath(projectId, workspaceId)}/files/status`, { signal }),
    readWorkspaceFile: (projectId: string, workspaceId: string, path: string, signal?: AbortSignal) =>
      http.get<WorkspaceTextFile>(`${workspacePath(projectId, workspaceId)}/file`, { query: { path }, signal }),
    saveWorkspaceFile: (projectId: string, workspaceId: string, path: string, text: string, version: string) =>
      http.put<WorkspaceTextFile>(`${workspacePath(projectId, workspaceId)}/file`, { text, version }, { query: { path } }),

    // Worktree changes and review comments
    getWorkspaceChanges: (projectId: string, workspaceId: string, signal?: AbortSignal) =>
      http.get<WorkspaceChanges>(changesPath(projectId, workspaceId), { signal }),
    createReviewComment: (projectId: string, workspaceId: string, input: CreateReviewCommentInput) =>
      http.post<ReviewComment>(`${changesPath(projectId, workspaceId)}/comments`, input),
    updateReviewComment: (projectId: string, workspaceId: string, id: string, body: string) =>
      http.patch<ReviewComment>(`${changesPath(projectId, workspaceId)}/comments/${seg(id)}`, { body }),
    deleteReviewComment: (projectId: string, workspaceId: string, id: string) =>
      http.delete(`${changesPath(projectId, workspaceId)}/comments/${seg(id)}`),

    // Environments and SSH hosts
    /** `refresh: true` re-detects local shells and WSL distributions first. */
    listEnvironments: (options: { refresh?: boolean; signal?: AbortSignal } = {}) =>
      http.get<Environment[]>("/environments", {
        query: options.refresh ? { refresh: true } : undefined,
        signal: options.signal,
      }),
    /** Answers from the server's cache unless `refresh`. A failed query is a 200 with `error`. */
    getEnvironmentDisks: (environmentId: string, options: { refresh?: boolean; compare?: boolean; signal?: AbortSignal } = {}) =>
      http.get<DiskInventory>(`/environments/${seg(environmentId)}/disks`, {
        query: { refresh: options.refresh || undefined, compare: options.compare || undefined },
        signal: options.signal,
      }),
    listSshHosts: (signal?: AbortSignal) => http.get<SshHost[]>("/ssh-hosts", { signal }),
    createSshHost: (input: SshHostInput) => http.post<SshHost>("/ssh-hosts", input),
    updateSshHost: (hostId: string, input: SshHostInput) =>
      http.put<SshHost>(`/ssh-hosts/${seg(hostId)}`, input),
    deleteSshHost: (hostId: string) => http.delete(`/ssh-hosts/${seg(hostId)}`),
    forgetSshPassword: (hostId: string) => http.delete(`/ssh-hosts/${seg(hostId)}/credential`),
    listDiscoveredSshHosts: (signal?: AbortSignal) =>
      http.get<DiscoveredSshHost[]>("/ssh-hosts/discovered", { signal }),

    // Studio-local NVMe profiles
    listSsdProfiles: (signal?: AbortSignal) =>
      http.get<{ profiles: SsdProfileSummary[] }>("/ssd-profiles", { signal }),
    getSsdProfile: (id: string, signal?: AbortSignal) => http.get<SsdProfile>(profilePath(id), { signal }),
    createSsdProfile: (input: Pick<SsdProfile, "name" | "serial" | "rules">) => http.post<SsdProfile>("/ssd-profiles", input),
    updateSsdProfile: (id: string, input: Omit<SsdProfile, "id">) => http.put<SsdProfile>(profilePath(id), input),
    deleteSsdProfile: (id: string, revision: string) => http.delete(profilePath(id), { query: { revision } }),
    listSsdDevices: (signal?: AbortSignal, target?: SsdCaptureTarget) =>
      http.get<{ devices: SsdDevice[]; message: string | null }>(`/ssd-profiles/devices${target ? `?${new URLSearchParams({ ...target })}` : ""}`, { signal }),
    captureSsdProfile: (deviceId: string, name: string, target?: SsdCaptureTarget) =>
      http.post<SsdProfile>("/ssd-profiles/capture", { device_id: deviceId, name, confirmed: true, ...target }),
    ssdCollectionSession: (target: SsdCaptureTarget, signal?: AbortSignal) =>
      http.get<SsdCollectorSession>(`/ssd-profiles/collector?${new URLSearchParams({ ...target })}`, { signal }),
    collectSsdTrace: ({ environment_id, connection_version, bdf, session_id, stopped, include_vendor, base }:
      SsdCaptureTarget & SsdCollectorSession & { base: SsdRule[] }) =>
      http.post<SsdCollection>("/ssd-profiles/collector", {
        environment_id, connection_version, bdf, session_id, stopped, include_vendor, base, confirmed: true,
      }),
    convertSsdTrace: (entries: SsdTraceEntry[], base: SsdRule[],
      incomplete?: { dropped: number; missed: number; accept_incomplete: true }) =>
      http.post<{ rules: SsdRule[]; preserved: number }>("/ssd-profiles/trace", { entries, latest: true, base, ...incomplete }),
    replaySsdCommand: (id: string, command: SsdCommand, revision: string) =>
      http.post<SsdReplay>(`${profilePath(id)}/replay`, command, { query: { revision } }),

    // Isolated virtual machines
    listVmTargets: (signal?: AbortSignal) => http.get<VmTarget[]>("/vms/targets", { signal }),
    getVmStatus: (target: VmTarget, signal?: AbortSignal) =>
      http.get<VmStatus>("/vms/status", { query: vmTargetInput(target), signal }),
    listVmNvmeControllers: (target: VmTarget, signal?: AbortSignal) =>
      http.get<{ multi?: boolean; controllers: VmNvmeController[] }>("/vms/nvme-controllers", { query: vmTargetInput(target), signal }),
    listVmPhysicalDisks: (target: VmTarget, signal?: AbortSignal) =>
      http.get<VmPhysicalDisks>("/vms/physical-disks", { query: vmTargetInput(target), signal }),
    startVm: (target: VmTarget, image: string) =>
      http.post<VmStatus>("/vms/start", {
        environment_id: target.id, image, target_version: target.target_version,
      }),
    stopVm: (target: VmTarget, vmId: string) =>
      http.post<VmStatus>("/vms/stop", { ...vmTargetInput(target), vm_id: vmId }),
    openVmConsole: (environmentId: string, vmId: string, workspaceId?: string, version?: string | null) =>
      http.post<Terminal>("/vms/console", { target_version: version ?? undefined, environment_id: environmentId, vm_id: vmId, workspace_id: workspaceId }),
    createVmMachine: (target: VmTarget, input: VmMachineInput) =>
      http.post<VmStatus>("/vms/machines/create", { ...vmTargetInput(target), ...input }),
    updateVmMachine: (target: VmTarget, machineId: string, input: VmMachineSettings) =>
      http.post<VmStatus>("/vms/machines/update", { ...vmTargetInput(target), machine_id: machineId, ...input }),
    deleteVmMachine: (target: VmTarget, machineId: string) =>
      http.post<VmStatus>("/vms/machines/delete", { ...vmTargetInput(target), machine_id: machineId, confirmed: true }),
    startVmMachine: (target: VmTarget, machineId: string, device?:
      | { physical_disk_ids: string[]; confirmed: true }
      | { nvme_controller_ids: string[]; confirmed: true; win11_acceptance?: string }
      | { ssd_profile_id: string; ssd_profile_revision: string; confirmed: true }) =>
      http.post<VmStatus>("/vms/machines/start", { ...vmTargetInput(target), machine_id: machineId, ...device }),
    powerVm: (target: VmTarget, vmId: string, action: VmPowerAction) =>
      http.post<VmStatus>("/vms/power", { ...vmTargetInput(target), vm_id: vmId, ...action }),
    deleteVmIso: (target: VmTarget, name: string) =>
      http.post<VmStatus>("/vms/isos/delete", { ...vmTargetInput(target), name, confirmed: true }),
    uploadVmIso: (target: VmTarget, file: File, options?: Omit<UploadOptions, "query">) =>
      http.upload<VmIsoUpload>("/vms/isos/upload", file, {
        ...options,
        query: { ...vmTargetInput(target), name: file.name, size: file.size },
      }),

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
    rerunTerminalArtifact: (terminalId: string) =>
      http.post<Terminal>(`${terminalPath(terminalId)}/rerun`),
    setTerminalTestDevices: (terminalId: string, input: TestDevicesInput) =>
      http.put<Terminal>(`${terminalPath(terminalId)}/test-devices`, input),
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
    /** Opens a new artifact terminal running the artifact (no capture from the UI). */
    runArtifact: (projectId: string, artifactId: string, input: ArtifactRunInput = {}) =>
      http.post<Terminal>(`${artifactPath(projectId, artifactId)}/run`, input),
    deployArtifact: (projectId: string, artifactId: string, input: ArtifactDeployInput) =>
      http.post<ArtifactDeployResult>(`${artifactPath(projectId, artifactId)}/deploy`, input),

    exec: (input: ExecInput, signal?: AbortSignal) =>
      http.post<ExecResult>("/exec", input, { signal }),

    /**
     * Opens the Windows folder picker on the server's desktop and resolves once the user chooses
     * (`path`) or cancels (`path: null`), so it can take as long as the user browses. 409
     * `dialog_open` while another one is open; 501 `unsupported` when the server is not on Windows.
     * Aborting the request makes the server close the window it opened.
     */
    pickFolder: (input: FolderDialogInput = {}, signal?: AbortSignal) =>
      http.post<FolderDialogResult>("/dialogs/folder", input, { signal }),

    listAgentProviders: (signal?: AbortSignal) =>
      http.get<AgentProviderCatalog>("/agent/providers", { signal }),
    getModels: (id: string) => http.get<ProviderModels>(`/agent/models/${seg(id)}`),
    getModelMounts: (id: string) =>
      http.get<{ revision: string; previous_mounts: string[]; previous_mount_projects?: Record<string, string> }>(`/agent/models/${seg(id)}/mounts`),
    refreshModels: (id: string) => http.post<ProviderModels>(`/agent/models/${seg(id)}`, {}),
    saveModels: (id: string, kind: string, revision: string, expected: ModelEdit[], models: ModelEdit[]) =>
      http.put<ProviderModels>(`/agent/models/${seg(id)}`, { kind, revision, expected, models }),
    getGatewayBudget: (signal?: AbortSignal) =>
      http.get<GatewayBudget | null>("/agent/gateway-budget", { signal }),
    /** 409 `provider_exists` when the id is taken (case-insensitive); 422 when invalid. */
    createLocalLLM: (input: LocalLLMInput) => http.post<LocalLLMFile>("/agent/local-llms", input),
    getLocalLLM: (localLlmId: string, signal?: AbortSignal) =>
      http.get<LocalLLMFile>(`/agent/local-llms/${seg(localLlmId)}`, { signal }),
    /** Replaces the whole file; 422 with the reason (file unchanged) when it does not validate. */
    updateLocalLLM: (localLlmId: string, text: string, expected_text: string) =>
      http.put<LocalLLMFile>(`/agent/local-llms/${seg(localLlmId)}`, { text, expected_text }),
    /** Removes the file; the provider's chat history stays. */
    deleteLocalLLM: (localLlmId: string) => http.delete(`/agent/local-llms/${seg(localLlmId)}`),
  };
}

export type StudioApi = ReturnType<typeof createStudioApi>;
