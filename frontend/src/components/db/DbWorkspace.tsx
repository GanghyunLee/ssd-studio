import { Database, Download, FileCode2, Pencil, Plus, RefreshCw, ShieldCheck, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { AgentProvider, Workspace } from "../../api";
import type { DbSource } from "../../api/studio";
import { isBusy, type AgentActivity } from "../../state/agentActivity";
import { scheduleRead } from "../../state/startRead";
import { useStudioDeps } from "../../state/StudioContext";
import { AgentChat, type AgentChatProps, type ColumnCandidates } from "../agent/AgentChat";
import { StudioAgentPanel, StudioDraftProvider } from "../agent/StudioAgentPanel";
import { useStudioAgentPicker, type StudioAgentPickerProps } from "../agent/useStudioAgentPicker";
import { Button } from "../ui/Button";
import { ConfirmDialog, Dialog } from "../ui/Dialog";
import { EmptyState, InlineError } from "../ui/Feedback";
import { DbExportDialog, DbExportProgress } from "./DbExport";
import { DbLibrary, type DbHistoryItem } from "./DbLibrary";
import { DbMarkdown } from "./DbMarkdown";
import { DbParameters, parameterNames, type DbParametersMap } from "./DbParameters";
import { DbResultTable } from "./DbResultTable";
import { StudioDock } from "../ui/StudioDock";
import { DbSchemaPanel } from "./DbSchemaPanel";
import { dbEngineName, DbSourceDialog, DbSourceEditor } from "./DbSourceDialog";
import { DbSqlEditor, useDbNames } from "./DbSqlEditor";
import { useDbOperations, type DbSelection } from "./useDbOperations";
import { useDbRecovery } from "./useDbRecovery";
import { DbTabs, useDbTabs } from "./DbTabs";
import "./DbWorkspace.css";

interface DbWorkspaceProps {
  workspace: Workspace | null;
  active: boolean;
  agentHost: HTMLElement | null;
  agentVisible: boolean;
}

const standalone: Workspace = {
  id: "_standalone", project_id: "", path: "", kind: "root",
  branch: null, head: null, is_main: false, locked: false, prunable: false,
};

function workspaceKey(workspace: Workspace) {
  return JSON.stringify([workspace.project_id, workspace.id]);
}

function sourceLabels(sources: DbSource[]) {
  const labels = new Map<string, string>();
  const counts = new Map<string, number>();
  for (const { id, name, engine } of sources) {
    const label = `${name} · ${dbEngineName[engine]}`;
    labels.set(id, label);
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  for (const [id, label] of labels) {
    if (counts.get(label)! > 1) labels.set(id, `${label} · ${id.slice(0, 8)}`);
  }
  return labels;
}

export function DbWorkspace({ workspace, active, agentHost, agentVisible }: DbWorkspaceProps) {
  const { api } = useStudioDeps();
  const [agentBody, setAgentBody] = useState<HTMLDivElement | null>(null);
  const [sources, setSources] = useState<DbSource[]>([]);
  const recovery = useDbRecovery(sources);
  const [sourceId, setSourceId] = useState("");
  const [histories, setHistories] = useState<Record<string, DbHistoryItem[]>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [dialog, setDialog] = useState<"register" | "edit" | null>(null);
  const [removing, setRemoving] = useState<DbSource | null>(null);
  const [pinned, setPinned] = useState<DbSelection | null>(null);
  const lockedRef = useRef(false);
  const request = useRef<AbortController | null>(null);
  const listed = useRef(false);
  const [attachments, setAttachments] = useState<Record<string, string[]>>({});
  const chatWorkspace = pinned?.workspace ?? workspace ?? standalone;
  const key = workspaceKey(chatWorkspace);
  const source = sources.find(({ id }) => id === sourceId);
  const locked = pinned !== null;
  const changingSource = loading || dialog !== null || removing !== null;
  const agentActive = active && agentVisible;
  const scope = source ? JSON.stringify([key, source.id]) : null;
  const { provider, pickerProps } = useStudioAgentPicker({
    scope,
    visible: agentActive,
    locked: locked || changingSource,
    operationLocked: lockedRef,
    pinnedProvider: pinned?.provider,
  });
  const labels = useMemo(() => sourceLabels(sources), [sources]);
  const label = labels.get(sourceId);
  const ready = source && source.credential_status !== "missing";

  useEffect(() => {
    setHistories((current) => Object.keys(current).every((id) => labels.has(id)) ? current :
      Object.fromEntries(Object.entries(current).filter(([id]) => labels.has(id))));
  }, [labels]);

  function replaceSource(updated: DbSource) {
    setSources(current => current.map(item => item.id === sourceId ? updated : item));
    setSourceId(updated.id);
    setDialog(null);
  }

  function selectCreated(created: DbSource) {
    setSources((current) => [...current, created]);
    setSourceId(created.id);
    setDialog(null);
  }

  const reportLock = useCallback((target: DbSelection | null) => {
    lockedRef.current = target !== null;
    setPinned(target);
  }, []);

  const refresh = useCallback(async () => {
    if (lockedRef.current || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError(null);
    try {
      const next = await api.listDbSources(controller.signal);
      if (controller.signal.aborted || lockedRef.current) return;
      setSources(next);
      setSourceId((previous) => next.some(({ id }) => id === previous) ? previous : "");
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure);
    } finally {
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [api]);

  useEffect(() => {
    if (!active || listed.current) return;
    return scheduleRead(() => {
      listed.current = true;
      void refresh();
    });
  }, [active, refresh]);
  useEffect(() => () => {
    request.current?.abort();
    request.current = null;
    listed.current = false;
  }, []);

  return (
    <div className="ss-db">
      <header className="ss-db__toolbar">
        <label className="ss-db__source">
          <Database size={17} aria-hidden /> 데이터 소스
          <select className="ss-select" value={sourceId} title={label} disabled={locked || changingSource || sources.length === 0}
            onChange={(event) => { if (!lockedRef.current) setSourceId(event.target.value); }}>
            <option value="">{loading ? "목록 불러오는 중…" : "소스 선택"}</option>
            {sources.map((item) => <option key={item.id} value={item.id}>{labels.get(item.id)}</option>)}
          </select>
        </label>
        <div className="ss-db__toolbar-actions">
          <Button size="sm" aria-label="소스 목록 새로 고침" title="소스 목록 새로 고침" busy={loading} disabled={locked || changingSource}
            icon={<RefreshCw size={14} aria-hidden />} onClick={() => void refresh()} />
          <Button size="sm" aria-label="선택한 소스 편집" disabled={!source || locked || changingSource}
            icon={<Pencil size={14} aria-hidden />} onClick={() => {
              if (!lockedRef.current && source) setDialog("edit");
            }} title="선택한 소스 편집" />
          <Button size="sm" aria-label="선택한 소스 제거" title="선택한 소스 제거" disabled={!source || locked || changingSource}
            icon={<Trash2 size={14} aria-hidden />} onClick={() => { if (!lockedRef.current && source) setRemoving(source); }} />
          <Button size="sm" icon={<Plus size={14} aria-hidden />} disabled={locked || changingSource}
            onClick={() => { if (!lockedRef.current) setDialog("register"); }}>소스 등록</Button>
        </div>
      </header>
      {active && dialog === "register" && <DbSourceDialog onClose={() => setDialog(null)} onCreated={selectCreated} />}
      {active && dialog === "edit" && source && (
        <DbSourceEditor source={source} onClose={() => setDialog(null)} onSaved={replaceSource} />
      )}
      {active && removing && <ConfirmDialog tone="danger" title="데이터 소스 제거" confirmLabel="소스 제거"
        message={<p>{labels.get(removing.id)} 소스와 저장된 비밀번호, SQL 즐겨찾기를 삭제할까요?</p>}
        onClose={() => setRemoving(null)} onConfirm={async () => {
          if (lockedRef.current) throw new Error("진행 중인 작업이 끝난 뒤 다시 시도하세요.");
          await api.deleteDbSource(removing.id);
          setSources((current) => current.filter(({ id }) => id !== removing.id));
          setSourceId((current) => current === removing.id ? "" : current);
        }} />}
      {source?.credential_status === "session" && <p role="status" className="ss-db__warning">
        비밀번호는 이번 세션에만 유지됩니다. 앱 재시작 후 다시 입력하세요.
      </p>}
      {error !== null && <InlineError title="소스 목록 조회 실패" error={error}
        onRetry={locked || changingSource ? undefined : refresh} />}
      {pinned && workspaceKey(workspace ?? standalone) !== key &&
        <p role="status" className="ss-db__warning">작업이 끝날 때까지 이전 Workspace의 연결을 유지합니다.</p>}
      <StudioAgentPanel host={agentHost} bodyRef={setAgentBody} provider={provider} label={label}
        empty={ready ? null : source ? "비밀번호 필요" : "데이터 소스 미연결"} />
      <StudioDraftProvider scope={scope}>
        {ready && source && label ? <DbSourcePane key={source.id} recovery={recovery} workspace={chatWorkspace} source={source}
          onScope={replaceSource}
          history={histories[source.id] ?? []} onHistory={(entry) => setHistories((current) => ({
            ...current, [source.id]: entry ? [entry, ...(current[source.id] ?? [])].slice(0, 100) : [],
          }))}
          label={label} provider={provider} active={active} agentActive={agentActive} pickerProps={pickerProps}
          agentHost={agentHost && agentBody} sourceChanging={changingSource} reportLock={reportLock} markdown={attachments[key] ?? []}
          onMarkdownChange={(paths) => setAttachments((current) => ({ ...current, [key]: paths }))} /> :
          !loading && (source || sources.length > 0 || error === null) && <EmptyState icon={<Database size={23} aria-hidden />}
            title={source ? "비밀번호 필요" : sources.length ? "데이터 소스를 선택하세요" : "등록된 데이터 소스 없음"}
            description={source ? "소스 편집에서 비밀번호를 입력하고 저장하세요." : sources.length ? undefined
              : "소스 등록에서 MySQL 또는 Oracle을 선택하세요."} />}
      </StudioDraftProvider>
    </div>
  );
}

function DbSourcePane({ recovery, workspace, source, label, provider, active, agentActive, agentHost, pickerProps, sourceChanging, onScope,
  reportLock, markdown, onMarkdownChange, history, onHistory,
}: {
  workspace: Workspace;
  recovery: ReturnType<typeof useDbRecovery>;
  source: DbSource;
  label: string;
  provider: AgentProvider | undefined;
  active: boolean;
  agentActive: boolean;
  agentHost: HTMLElement | null;
  pickerProps: StudioAgentPickerProps;
  sourceChanging: boolean;
  onScope: (updated: DbSource) => void;
  reportLock: (target: DbSelection | null) => void;
  markdown: string[];
  onMarkdownChange: (paths: string[]) => void;
  history: DbHistoryItem[];
  onHistory: (entry: DbHistoryItem | null) => void;
}) {
  const { api } = useStudioDeps();
  const [candidates, setCandidates] = useState<{ key: string; page: ColumnCandidates }>();
  const { remember, flush } = recovery;
  const entry = recovery.get(source.id);
  const enabled = entry?.enabled ?? !!source.tabs;
  const model = useDbTabs(entry?.snapshot ?? source.tabs);
  const { names, add } = useDbNames();
  const snapshot = useMemo(() => ({
    sql: model.tabs.map((item) => item.sql), selected: model.tabs.indexOf(model.tab),
  }), [model.tabs, model.tab]);
  useEffect(() => { remember(source, snapshot); }, [remember, source, snapshot]);
  useEffect(() => () => { void flush(source.id); }, [flush, source.id]);
  const { tab, update } = model;
  const { sql, draft, values, result, error } = tab;
  const key = workspaceKey(workspace);
  const {
    others, operation, activity, onActivity, locked, saveScope, loadDraft, review, execute,
    exportJob, openExport, closeExport, confirmation, closeConfirmation, canSend,
  } = useDbOperations({ model, source, sourceChanging, workspace, provider, reportLock, onScope, onHistory });

  function edit(input: string, parameters: DbParametersMap) {
    update({ sql: input, values: parameters, draft: null, error: null,
      result: result && { ...result, edited: true } });
  }

  return (
    <>
      <StudioDock title="DB 탐색기" label="데이터베이스 탐색" inspector={(expanded) => <>
          <DbSchemaPanel onNames={add} visible={active && expanded} sourceId={source.id} locked={locked} onPreview={(table) => void loadDraft("preview", table)}
            candidates={candidates?.key === key ? candidates.page : undefined}
            scopeLocked={exportJob.busy} scoped={source.oracle_scoped}
            onScope={source.engine === "oracle" ? saveScope : undefined}
            onExport={exportJob.busy ? undefined : openExport} />
          <DbMarkdown key={key} workspace={workspace === standalone ? null : workspace} paths={markdown} locked={locked} active={active}
            onChange={onMarkdownChange} />
      </>}>
        <div className="ss-db__editor-stack">
          <section className="ss-db__panel ss-db__editor" aria-label="SQL 편집기">
            <header className="ss-db__panel-header">
              <h3><FileCode2 size={16} aria-hidden /> SQL 편집기</h3>
              <div className="ss-db__toolbar-actions">
                <DbLibrary sourceId={source.id} active={active} locked={locked} sql={sql} history={history}
                  onClearHistory={() => onHistory(null)} onOpen={(input) => { if (!locked) model.open(input); }} />
                <span className="ss-db__readonly"><ShieldCheck size={14} aria-hidden /> 읽기 전용</span>
              </div>
            </header>
            <DbTabs model={model} locked={locked} active={active} />
            {model.tabs.map((item) => <DbSqlEditor key={item.id} editor={item === tab ? model.editor : null}
              hidden={item !== tab} locked={locked} sql={item.sql} engine={source.engine} scoped={source.oracle_scoped}
              names={names} onReview={review}
              onEdit={(input) => {
                if (!Object.keys(values).length) return edit(input, values);
                const used = new Set(parameterNames(input));
                edit(input, Object.fromEntries(Object.entries(values).filter(([name]) => used.has(name))));
              }} />)}
            <DbParameters key={`params-${tab.id}`} sql={sql} values={values} locked={locked} onChange={(next) => edit(sql, next)} />
            <div className="ss-db__toolbar-actions ss-db__hint">
              <label className="ss-db__plan-option">
                <input type="checkbox" checked={enabled} disabled={locked}
                  onChange={(e) => remember(source, snapshot, e.target.checked)} /> 재시작 후 탭 복원
              </label>
              <span>SQL 원문 평문 저장 · 입력 파라미터 및 결과 제외</span>
              {entry?.status === "pending" && <span>저장 중…</span>}
              {entry?.status === "saved" && <span>저장됨</span>}
              {entry?.status === "conflict" && <span role="alert">저장본과 달라 자동 저장이 중지되었습니다.
                <Button size="sm" disabled={locked} onClick={() => remember(source, snapshot, true)}>현재 탭으로 덮어쓰기</Button>
              </span>}
              {entry?.status === "failed" && <span role="alert">저장 변경 실패 · 소스 목록 새로 고침으로 저장 상태를 확인하세요.
                <Button size="sm" onClick={() => remember(source, snapshot, enabled)}>다시 시도</Button>
              </span>}
            </div>
            <div className="ss-db__editor-footer">
              <span className="ss-db__hint" role="status">
                {operation?.kind === "execute" ? <QueryProgress start={operation.start} onCancel={() => api.cancelDbQuery(source.id, operation.id)} /> : operation?.kind === "draft" ? "에이전트 초안 불러오는 중…"
                  : operation?.kind === "preview" ? "미리보기 SQL 검증 중…"
                  : operation?.kind === "review" ? "SQL 검증 중…" : draft ? "검증된 SQL 초안"
                  : "자동 완성 Ctrl+Space · 실행 검토 Ctrl+Enter"}
              </span>
              <div className="ss-db__toolbar-actions">
                <Button icon={<Download size={15} aria-hidden />} disabled={locked || !sql.trim() || exportJob.busy}
                  onClick={() => openExport(null)}>SQL 결과 내보내기</Button>
                <Button variant="primary" busy={operation?.kind === "review"} disabled={locked || !sql.trim()}
                  title="실행 검토 (Ctrl+Enter)" onClick={review}>실행 검토</Button>
              </div>
            </div>
          </section>
          {error !== null && <InlineError error={error} />}
          <DbExportProgress {...exportJob} />
          {result?.previous && <p role="status" className="ss-db__warning">이전 조회 결과를 표시하고 있습니다.</p>}
          {result?.table && <p className="ss-db__hint ss-db__confirmation-source">{result.table} 미리보기 · 최대 50행</p>}
          {result && <DbResultTable key={result.draftId} result={result.data} elapsed={result.elapsed} previewTable={result.table}
            active={active} executedSql={result.executedSql} edited={result.edited}
            others={others} />}
        </div>
      </StudioDock>
      {active && operation?.kind === "export" && <DbExportDialog source={source} label={label} table={operation.table} sql={sql} parameters={operation.parameters}
        workspacePath={workspace.prunable ? "" : workspace.path} initialFormat={operation.table ? undefined : draft?.export_format}
        onClose={closeExport} onStartError={exportJob.reload} onStarted={(job) => {
          exportJob.started(job);
          closeExport();
        }} />}
      {confirmation && <QueryConfirmation active={active} label={label} sql={confirmation.draft.sql}
        onClose={closeConfirmation} execute={execute} />}
      {agentHost && provider && createPortal(<DbConversation key={JSON.stringify([key, provider.id])} workspace={workspace} provider={provider}
        active={agentActive} runtimeBusy={isBusy(activity)} onActivity={onActivity} pickerProps={pickerProps} db={{ sourceId: source.id, markdown,
          canSend,
          onColumns: (page) => setCandidates({ key, page }),
          onDraft: (id) => void loadDraft("draft", id),
        }} />, agentHost)}
    </>
  );
}

function QueryConfirmation({ active, label, sql, onClose, execute }: {
  active: boolean;
  label: string;
  sql: string;
  onClose: () => void;
  execute: (includePlan: boolean) => Promise<void>;
}) {
  const cancel = useRef<HTMLButtonElement>(null);
  const [includePlan, setIncludePlan] = useState(false);
  if (!active) return null;
  return <Dialog title="SQL 실행 확인" size="lg" onClose={onClose}
    initialFocusRef={cancel} footer={<>
      <Button ref={cancel} variant="ghost" onClick={onClose}>취소</Button>
      <Button variant="primary" onClick={() => void execute(includePlan)}>조회 실행</Button>
    </>}>
    <p className="ss-db__confirmation-source"><strong>데이터 소스</strong> {label}</p>
    <pre className="ss-db__confirmation-sql">{sql}</pre>
    <label className="ss-db__plan-option"><input type="checkbox" checked={includePlan}
      onChange={(event) => setIncludePlan(event.target.checked)} /> 실행 계획도 조회</label>
  </Dialog>;
}

function QueryProgress({ start, onCancel }: { start: number; onCancel: () => Promise<void> }) {
  const [seconds, setSeconds] = useState(0);
  const [state, setState] = useState<"running" | "cancelling" | "failed">("running");
  useEffect(() => {
    const timer = window.setInterval(() => setSeconds(Math.floor((Date.now() - start) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [start]);
  return <>
    {state === "cancelling" ? "취소 요청 중 · 연결 정리 대기" : state === "failed" ? "취소 요청 실패" : "조회 실행 중…"} {seconds}초{" "}
    <Button size="sm" disabled={state === "cancelling"} onClick={() => {
      setState("cancelling");
      void onCancel().catch(() => setState("failed"));
    }}>조회 취소</Button>
  </>;
}

function DbConversation({ workspace, provider, active, runtimeBusy, onActivity, db, pickerProps }: {
  workspace: Workspace;
  provider: AgentProvider;
  active: boolean;
  runtimeBusy: boolean;
  onActivity: (activity: AgentActivity) => void;
  db: NonNullable<AgentChatProps["db"]>;
  pickerProps: StudioAgentPickerProps;
}) {
  const [session, setSession] = useState<string>();
  return <AgentChat workspace={workspace} provider={provider} active={active} sessionId={session}
    runtimeBusy={runtimeBusy}
    onSessionChange={(id) => setSession(id ?? undefined)} activeTerminal={null} onActivity={onActivity} db={db}
    {...pickerProps} />;
}
