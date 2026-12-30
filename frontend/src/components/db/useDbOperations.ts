import { useCallback, useEffect, useRef, useState } from "react";
import type { AgentProvider, Workspace } from "../../api";
import type { DbDraft, DbSource, DbSourceSettings } from "../../api/studio";
import { isBusy, type AgentActivity } from "../../state/agentActivity";
import { useStudioDeps } from "../../state/StudioContext";
import { useDbExport, type ExportTable } from "./DbExport";
import type { DbHistoryItem } from "./DbLibrary";
import { queryParameters, type DbParametersMap } from "./DbParameters";
import { fitsResultBudget, type useDbTabs } from "./DbTabs";

export interface DbSelection {
  workspace: Workspace;
  provider: AgentProvider | undefined;
}

type DraftOperation = "draft" | "review" | "preview";
type QueryOperation =
  | { kind: DraftOperation | "scope" }
  | { kind: "execute"; id: string; start: number }
  | { kind: "export" | "suggestedExport"; table: ExportTable | null; parameters?: DbParametersMap };

interface Options extends DbSelection {
  model: ReturnType<typeof useDbTabs>;
  source: DbSource;
  sourceChanging: boolean;
  reportLock: (target: DbSelection | null) => void;
  onScope: (updated: DbSource) => void;
  onHistory: (entry: DbHistoryItem | null) => void;
}

export function useDbOperations({ model, source, sourceChanging, workspace, provider, reportLock, onScope, onHistory }: Options) {
  const { api } = useStudioDeps();
  const { tab, update } = model;
  const { sql, draft, values, result } = tab;
  const others = model.tabs.flatMap((item) => item.id === tab.id || !item.result ? [] : [{
    id: item.id, label: `SQL ${item.id}${item.result.table ? " · " + item.result.table : ""}`, result: item.result.data,
  }]);
  const exportJob = useDbExport(source.id);
  const [confirmation, setConfirmation] = useState<{ draft: DbDraft; table?: string } | null>(null);
  const [activity, setActivity] = useState<AgentActivity>();
  const [operation, setOperation] = useState<QueryOperation | null>(null);
  const agentActivity = useRef<AgentActivity | undefined>(undefined);
  const currentOperation = useRef<QueryOperation | null>(null);
  const request = useRef<AbortController | null>(null);
  const locked = isBusy(activity) || operation !== null || sourceChanging || confirmation !== null;
  useEffect(() => () => request.current?.abort(), []);

  const updateOperation = useCallback((next: QueryOperation | null) => {
    currentOperation.current = next;
    setOperation(next);
    reportLock(isBusy(agentActivity.current) || next !== null ? { workspace, provider } : null);
  }, [reportLock, workspace, provider]);

  const onActivity = useCallback((activity: AgentActivity) => {
    agentActivity.current = activity;
    setActivity(activity);
    updateOperation(currentOperation.current);
  }, [updateOperation]);

  // The stream and the draft GET can finish in either order. Check the latest job at review time.
  const exportAvailable = exportJob.job !== undefined && !exportJob.busy && !exportJob.error;
  useEffect(() => {
    if (operation?.kind !== "suggestedExport" || isBusy(activity) || currentOperation.current !== operation) return;
    updateOperation(activity === "completed" && exportAvailable ? { ...operation, kind: "export" } : null);
  }, [activity, operation, exportAvailable, updateOperation]);

  async function loadDraft(kind: DraftOperation, input: string) {
    if (confirmation || sourceChanging || (kind !== "draft" && isBusy(agentActivity.current))) return;
    const current = currentOperation.current;
    const replacesDraft = kind === "draft" && (current?.kind === "draft" || current?.kind === "suggestedExport");
    if (current && !replacesDraft) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    update({ error: null, ...(kind === "review" && { draft: null }) });
    updateOperation({ kind });
    let after: QueryOperation | null = null;
    try {
      const next = kind === "draft" ? await api.getDbDraft(input, controller.signal)
        : kind === "preview" ? await api.createDbPreview(source.id, input, controller.signal)
          : await api.createDbDraft(source.id, input, controller.signal, queryParameters(input, values));
      if (controller.signal.aborted) return;
      if (next.source_id !== source.id || (kind === "draft" && next.id !== input)) {
        throw new Error("선택한 소스의 SQL 초안을 찾을 수 없습니다.");
      }
      if (kind === "preview") {
        // A profile may have been changed in another window while the draft was in flight.
        const sources = await api.listDbSources(controller.signal);
        if (controller.signal.aborted) return;
        if (!sources.some(({ id }) => id === source.id)) {
          throw new Error("DB 소스를 찾을 수 없습니다. 소스 목록을 새로 고치세요.");
        }
        setConfirmation({ draft: next, table: input });
      } else if (kind === "draft") {
        const proposed = next.input_sql ?? next.sql;
        if (sql.trim() || result) {
          if (!model.open(proposed, next)) return;
        } else update({ sql: proposed, draft: next, values: next.parameters ?? {} });
        if (next.export_format) {
          after = { kind: "suggestedExport", table: null, parameters: next.parameters };
        }
      } else {
        update({ sql: next.input_sql ?? next.sql, draft: next });
        setConfirmation({ draft: next });
      }
    } catch (failure) {
      if (!controller.signal.aborted) update({ error: failure });
    } finally {
      if (!controller.signal.aborted) {
        request.current = null;
        updateOperation(after);
      }
    }
  }

  function review() {
    if (isBusy(agentActivity.current) || currentOperation.current || !sql.trim() || sourceChanging || confirmation) return;
    if (draft && (draft.input_sql ?? draft.sql) === sql) {
      setConfirmation({ draft });
    } else void loadDraft("review", sql);
  }

  async function execute(includePlan: boolean) {
    if (!confirmation || confirmation.draft.source_id !== source.id || isBusy(agentActivity.current) ||
      currentOperation.current || sourceChanging) return;
    const { draft: approved, table } = confirmation;
    if (table === undefined) {
      if (approved !== draft || sql !== (approved.input_sql ?? approved.sql)) return;
      update({ draft: null });
    }
    setConfirmation(null);
    update({ error: null, result: result && { ...result, previous: true } });
    const record = { sql: table === undefined ? sql : approved.input_sql ?? approved.sql, at: Date.now() };
    updateOperation({ kind: "execute", id: approved.id, start: record.at });
    try {
      const data = await api.executeDbDraft(source.id, approved.id, includePlan);
      if (fitsResultBudget([...others.map((other) => other.result), data])) {
        update({ result: { draftId: approved.id, data, table, executedSql: approved.sql, edited: false, elapsed: Date.now() - record.at } });
      } else {
        update({ error: new Error("조회는 성공했지만 결과 보관 한도를 넘었습니다. 다른 탭을 닫거나 조회 범위를 줄여 다시 실행하세요.") });
      }
      onHistory({ ...record, success: true, rows: data.rows.length });
    } catch (failure) {
      update({ error: failure });
      onHistory({ ...record, success: false });
    } finally {
      updateOperation(null);
    }
  }

  function exportLocked() {
    return locked || isBusy(agentActivity.current) || !!currentOperation.current || exportJob.busy;
  }

  function openExport(table: ExportTable | null) {
    if (exportLocked()) return;
    try {
      updateOperation({ kind: "export", table, parameters: table ? undefined : queryParameters(sql, values) });
    } catch (error) {
      update({ error });
      return;
    }
  }

  async function saveScope(edit: DbSourceSettings) {
    if (exportLocked()) throw new Error("진행 중인 작업이 끝난 뒤 다시 시도하세요.");
    updateOperation({ kind: "scope" });
    try {
      onScope(await api.updateDbSource(source.id, edit));
    } finally {
      updateOperation(null);
    }
  }

  return {
    others, operation, activity, onActivity, locked, saveScope, loadDraft, review, execute,
    exportJob, openExport, closeExport: () => updateOperation(null),
    confirmation, closeConfirmation: () => setConfirmation(null),
    canSend: () => !currentOperation.current && !confirmation && !sourceChanging,
  };
}
