import type { HttpClient } from "./http";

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

export function createDbApi(http: HttpClient) {
  const seg = encodeURIComponent;
  const sourcePath = (id: string) => `/db/sources/${seg(id)}`;
  const favoritePath = (id: string, favoriteId: string) => `${sourcePath(id)}/favorites/${seg(favoriteId)}`;
  return {
    listDbSources: (signal?: AbortSignal) => http.get<DbSource[]>("/db/sources", { signal }),
    dbCatalog: (source_id: string, owner: string | undefined, search: string, table_search: string, offset: number, signal: AbortSignal) =>
      http.post<{ names: string[]; truncated: boolean; own_schema?: boolean }>("/db/catalog", { source_id, owner, search, table_search, offset }, { signal }),
    testDbSource: (input: DbSourceInput) => http.post<{ ok: true }>("/db/test", input),
    createDbSource: (input: DbSourceInput) => http.post<DbSource>("/db/sources", input),
    getDbSourceSettings: (id: string, signal?: AbortSignal) =>
      http.get<DbSourceSettings>(sourcePath(id), { signal }),
    testDbSourceEdit: (id: string, input: DbSourceEdit) =>
      http.post<{ ok: true }>(`${sourcePath(id)}/test`, input),
    updateDbSource: (id: string, input: DbSourceEdit) =>
      http.put<DbSource>(sourcePath(id), input),
    deleteDbSource: (id: string) => http.delete(sourcePath(id)),
    listDbFavorites: (id: string, signal?: AbortSignal) =>
      http.get<DbFavorite[]>(`${sourcePath(id)}/favorites`, { signal }),
    addDbFavorite: (id: string, input: Omit<DbFavorite, "id">) =>
      http.post<DbFavorite>(`${sourcePath(id)}/favorites`, input),
    editDbFavorite: (id: string, favoriteId: string, input: Omit<DbFavorite, "id">) =>
      http.put<DbFavorite>(favoritePath(id, favoriteId), input),
    deleteDbFavorite: (id: string, favoriteId: string) =>
      http.delete(favoritePath(id, favoriteId)),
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
      http.get<DbExportStatus | null>(`${sourcePath(sourceId)}/export`, { signal }),
    cancelDbExport: (id: string) => http.post<DbExportStatus>(`/db/exports/${seg(id)}/cancel`, {}),
    openDbExport: (id: string, app: "default" | "explorer") =>
      http.post<void>(`/db/exports/${seg(id)}/open`, { app }),
    saveDbTabs: (id: string, tabs: DbTabSnapshot | null, generation: number | null) =>
      http.put<{ generation: number }>(`${sourcePath(id)}/tabs`, { tabs, generation }),
    cancelDbQuery: (sourceId: string, draftId: string) =>
      http.post<void>(`/db/execute/${seg(draftId)}/cancel`, { source_id: sourceId }),
    executeDbDraft: (sourceId: string, draftId: string, includePlan = false) =>
      http.post<DbResult>("/db/execute", {
        source_id: sourceId, draft_id: draftId, confirmed: true, ...(includePlan && { include_plan: true }),
      }),
  };
}
