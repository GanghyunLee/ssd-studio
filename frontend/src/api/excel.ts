import type { HttpClient } from "./http";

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

export function createExcelApi(http: HttpClient) {
  const resultPath = (id: string) => `/excel/results/${encodeURIComponent(id)}`;
  return {
    listExcelBooks: (signal?: AbortSignal) => http.get<ExcelBook[]>("/excel/books", { signal }),
    applyExcelScope: (book_id: string, sheets: ExcelSheetPick[], signal: AbortSignal) =>
      http.post<{ book_id: string; scope_id: string }>("/excel/scopes", { book_id, sheets }, { signal }),
    getExcelResult: (id: string, signal?: AbortSignal) =>
      http.get<ExcelResultRecord>(resultPath(id), { signal }),
    getExcelPage: (id: string, offset: number, limit: number, signal: AbortSignal) =>
      http.get<ExcelResultRecord>(resultPath(id), { query: { offset, limit }, signal }),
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
  };
}
