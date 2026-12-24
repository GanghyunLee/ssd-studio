import { Bot, Database, FileCode2, Pencil, Plug, Plus, RefreshCw, ShieldCheck, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { AgentProvider, Workspace } from "../../api";
import type { DbDraft, DbResult, DbSource } from "../../api/studio";
import { isBusy, type AgentActivity } from "../../state/agentActivity";
import { useAgentProviders } from "../../state/catalog";
import { useStudioDeps } from "../../state/StudioContext";
import { AgentChat, type AgentChatProps } from "../agent/AgentChat";
import { Button } from "../ui/Button";
import { ConfirmDialog, Dialog } from "../ui/Dialog";
import { EmptyState, InlineError } from "../ui/Feedback";
import { DbMarkdown } from "./DbMarkdown";
import { DbProfilesDialog } from "./DbProfilesDialog";
import { DbResultTable } from "./DbResultTable";
import { DbSchemaPanel } from "./DbSchemaPanel";
import { dbEngineName, DbSourceDialog, DbSourceEditor } from "./DbSourceDialog";
import "./DbWorkspace.css";

interface DbWorkspaceProps {
  workspace: Workspace | null;
  active: boolean;
  agentHost: HTMLElement | null;
  agentVisible: boolean;
}

interface DbSelection {
  workspace: Workspace;
  provider: AgentProvider | undefined;
}

const standalone: Workspace = {
  id: "_standalone", project_id: "", path: "", kind: "root",
  branch: null, head: null, is_main: false, locked: false, prunable: false,
};

function workspaceKey(workspace: Workspace) {
  return JSON.stringify([workspace.project_id, workspace.id]);
}

function sourceLabel(source: DbSource, sources: DbSource[]) {
  const duplicate = sources.some((other) => other.id !== source.id && other.name === source.name && other.engine === source.engine);
  return `${source.name} · ${dbEngineName[source.engine]}${duplicate ? ` · ${source.id.slice(0, 8)}` : ""}`;
}

export function DbWorkspace({ workspace, active, agentHost, agentVisible }: DbWorkspaceProps) {
  const { api } = useStudioDeps();
  const catalog = useAgentProviders();
  const providers = (catalog.data?.providers ?? []).filter(({ kind, available }) =>
    available && (kind === "claude" || kind === "codex" || kind === "local" || kind === "openai"));
  const [providerId, setProviderId] = useState("");
  const [sources, setSources] = useState<DbSource[]>([]);
  const [sourceId, setSourceId] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [dialog, setDialog] = useState<"register" | "profiles" | "edit" | "editProfile" | null>(null);
  const [removing, setRemoving] = useState<DbSource | null>(null);
  const [pinned, setPinned] = useState<DbSelection | null>(null);
  const lockedRef = useRef(false);
  const request = useRef<AbortController | null>(null);
  const listed = useRef(false);
  const [attachments, setAttachments] = useState<Record<string, string[]>>({});
  const chatWorkspace = pinned?.workspace ?? workspace ?? standalone;
  const key = workspaceKey(chatWorkspace);
  const provider = pinned ? pinned.provider : providers.find(({ id }) => id === providerId);
  const selectableProviders = provider && !providers.some(({ id }) => id === provider.id) ? [...providers, provider] : providers;
  const source = sources.find(({ id }) => id === sourceId);
  const locked = pinned !== null;
  const changingSource = loading || dialog !== null || removing !== null;

  function invalidateProfile(profileId: string) {
    setSources((current) => current.filter((item) => item.profile_id !== profileId));
    if (source?.profile_id === profileId) setSourceId("");
    if (dialog === "editProfile") setDialog("profiles");
  }

  function selectCreated(created: DbSource) {
    if (created.profile_id) invalidateProfile(created.profile_id);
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
    listed.current = true;
    void refresh();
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
          <select className="ss-select" value={sourceId} disabled={locked || changingSource || sources.length === 0}
            onChange={(event) => { if (!lockedRef.current) setSourceId(event.target.value); }}>
            <option value="">소스 선택</option>
            {sources.map((item) => <option key={item.id} value={item.id}>{sourceLabel(item, sources)}</option>)}
          </select>
        </label>
        <div className="ss-db__toolbar-actions">
          <Button size="sm" aria-label="소스 목록 새로 고침" busy={loading} disabled={locked || changingSource}
            icon={<RefreshCw size={14} aria-hidden />} onClick={() => void refresh()} />
          <Button size="sm" aria-label="선택한 소스 편집" disabled={!source || locked || changingSource}
            icon={<Pencil size={14} aria-hidden />} onClick={() => {
              if (!lockedRef.current && source) setDialog(source.profile_id ? "editProfile" : "edit");
            }}>
            편집
          </Button>
          <Button size="sm" aria-label="선택한 소스 제거" disabled={!source || locked || changingSource}
            icon={<Trash2 size={14} aria-hidden />} onClick={() => { if (!lockedRef.current && source) setRemoving(source); }} />
          <Button size="sm" icon={<Plus size={14} aria-hidden />} disabled={locked || changingSource}
            onClick={() => { if (!lockedRef.current) setDialog("register"); }}>소스 등록</Button>
          <Button size="sm" variant="primary" icon={<Plug size={14} aria-hidden />} disabled={locked || changingSource}
            onClick={() => { if (!lockedRef.current) setDialog("profiles"); }}>연결 프로필</Button>
        </div>
      </header>
      {active && dialog === "register" && <DbSourceDialog onClose={() => setDialog(null)} onCreated={selectCreated} />}
      {active && dialog === "edit" && source && !source.profile_id && (
        <DbSourceEditor sourceId={source.id} onClose={() => setDialog(null)} onSaved={(updated) => {
          setSources((current) => current.map((item) => item.id === source.id ? updated : item));
          setSourceId(updated.id);
          setDialog(null);
        }} />
      )}
      {active && (dialog === "profiles" || dialog === "editProfile") &&
        <DbProfilesDialog sources={sources} initialId={source?.profile_id ?? null} initialEdit={dialog === "editProfile"}
          onClose={() => setDialog(null)} onConnected={selectCreated} onInvalidate={invalidateProfile} />}
      {active && removing && <ConfirmDialog tone="danger" title="데이터 소스 제거" confirmLabel="소스 제거"
        message={<p>{sourceLabel(removing, sources)} 연결을 등록 목록에서 제거할까요?</p>}
        onClose={() => setRemoving(null)} onConfirm={async () => {
          if (lockedRef.current) throw new Error("진행 중인 작업이 끝난 뒤 다시 시도하세요.");
          await api.deleteDbSource(removing.id);
          setSources((current) => current.filter(({ id }) => id !== removing.id));
          setSourceId((current) => current === removing.id ? "" : current);
        }} />}
      {error !== null && <InlineError title="소스 목록을 불러오지 못했습니다" error={error} />}
      {pinned && workspaceKey(workspace ?? standalone) !== key &&
        <p role="status" className="ss-db__warning">작업이 끝날 때까지 이전 Workspace의 연결을 유지합니다.</p>}
      {agentHost && createPortal(
        <div className="ss-agent__bar">
          <Bot className="ss-agent__bar-icon" size={16} aria-hidden />
          <h2 className="ss-agent__title">DB 에이전트</h2>
          <select className="ss-select ss-db__provider" aria-label="에이전트 제공자" value={provider?.id ?? ""}
            disabled={locked || changingSource} onChange={(event) => { if (!lockedRef.current) setProviderId(event.target.value); }}>
            <option value="">모델 없이 조회</option>
            {selectableProviders.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
          </select>
        </div>, agentHost,
      )}
      {source ? <DbSourcePane key={source.id} workspace={chatWorkspace} source={source}
        label={sourceLabel(source, sources)} provider={provider} active={active} agentActive={active && agentVisible}
        agentHost={agentHost} sourceChanging={changingSource} reportLock={reportLock} markdown={attachments[key] ?? []}
        onMarkdownChange={(paths) => setAttachments((current) => ({ ...current, [key]: paths }))} /> :
        !loading && <EmptyState icon={<Database size={23} aria-hidden />}
          title={sources.length ? "데이터 소스를 선택하세요" : "조회할 데이터베이스를 연결하세요"}
          description={sources.length ? "소스를 선택하면 테이블을 탐색하고 SQL을 검토할 수 있습니다."
            : "연결 프로필을 열어 MySQL 또는 Oracle에 연결하거나 이번 세션에만 소스를 등록하세요."} />}
      {agentHost && (!source || !provider) && createPortal(
        <EmptyState compact icon={<Bot size={20} aria-hidden />}
          title={provider ? "데이터 소스를 선택하세요" : "모델 없이 조회 중"}
          description={provider ? "연결된 소스의 스키마를 살펴보고 SQL 초안을 제안합니다."
            : "SQL을 직접 작성하거나 제공자를 선택해 초안을 요청하세요."} />, agentHost,
      )}
    </div>
  );
}

type DraftOperation = "draft" | "review" | "preview";
type QueryOperation = DraftOperation | "execute";

function DbSourcePane({ workspace, source, label, provider, active, agentActive, agentHost, sourceChanging,
  reportLock, markdown, onMarkdownChange,
}: {
  workspace: Workspace;
  source: DbSource;
  label: string;
  provider: AgentProvider | undefined;
  active: boolean;
  agentActive: boolean;
  agentHost: HTMLElement | null;
  sourceChanging: boolean;
  reportLock: (target: DbSelection | null) => void;
  markdown: string[];
  onMarkdownChange: (paths: string[]) => void;
}) {
  const { api } = useStudioDeps();
  const [sql, setSql] = useState("");
  const [draft, setDraft] = useState<DbDraft | null>(null);
  const [confirmation, setConfirmation] = useState<{ draft: DbDraft; table?: string } | null>(null);
  const [includePlan, setIncludePlan] = useState(false);
  const [result, setResult] = useState<{ data: DbResult; table: string | undefined } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [running, setRunning] = useState(false);
  const [operation, setOperation] = useState<QueryOperation | null>(null);
  const agentRunning = useRef(false);
  const currentOperation = useRef<QueryOperation | null>(null);
  const request = useRef<AbortController | null>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const locked = running || operation !== null || sourceChanging || confirmation !== null;
  const key = workspaceKey(workspace);
  useEffect(() => () => request.current?.abort(), []);

  const onActivity = useCallback((activity: AgentActivity) => {
    agentRunning.current = isBusy(activity);
    setRunning(agentRunning.current);
    reportLock(agentRunning.current || currentOperation.current !== null ? { workspace, provider } : null);
  }, [reportLock, workspace, provider]);

  const updateOperation = useCallback((next: QueryOperation | null) => {
    currentOperation.current = next;
    setOperation(next);
    reportLock(agentRunning.current || next !== null ? { workspace, provider } : null);
  }, [reportLock, workspace, provider]);

  async function loadDraft(kind: DraftOperation, input: string) {
    if (confirmation || sourceChanging || (kind !== "draft" && agentRunning.current)) return;
    if (currentOperation.current && !(kind === "draft" && currentOperation.current === "draft")) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setError(null);
    if (kind !== "preview") setDraft(null);
    setIncludePlan(false);
    updateOperation(kind);
    try {
      const next = kind === "draft" ? await api.getDbDraft(input, controller.signal)
        : kind === "preview" ? await api.createDbPreview(source.id, input, controller.signal)
          : await api.createDbDraft(source.id, input, controller.signal);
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
      } else {
        setSql(next.sql);
        setDraft(next);
        if (kind === "review") setConfirmation({ draft: next });
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure);
    } finally {
      if (!controller.signal.aborted) updateOperation(null);
    }
  }

  function review() {
    if (agentRunning.current || currentOperation.current || !sql.trim() || sourceChanging || confirmation) return;
    if (draft && draft.sql === sql) {
      setIncludePlan(false);
      setConfirmation({ draft });
    } else void loadDraft("review", sql);
  }

  async function execute() {
    if (!confirmation || confirmation.draft.source_id !== source.id || agentRunning.current ||
      currentOperation.current || sourceChanging) return;
    const { draft: approved, table } = confirmation;
    if (table === undefined) {
      if (approved !== draft || sql !== approved.sql) return;
      setDraft(null);
    }
    setConfirmation(null);
    setResult(null);
    setError(null);
    updateOperation("execute");
    try {
      const data = await api.executeDbDraft(source.id, approved.id, includePlan);
      setResult({ data, table });
    } catch (failure) {
      setError(failure);
    } finally {
      updateOperation(null);
    }
  }

  return (
    <>
      <div className="ss-db__body">
        <aside className="ss-db__inspector" aria-label="데이터베이스 탐색">
          <DbSchemaPanel sourceId={source.id} locked={locked} onPreview={(table) => void loadDraft("preview", table)} />
          <DbMarkdown key={key} workspace={workspace === standalone ? null : workspace} paths={markdown} locked={locked} active={active}
            onChange={onMarkdownChange} />
        </aside>
        <div className="ss-db__editor-stack">
          <section className="ss-db__panel ss-db__editor" aria-label="SQL 편집기">
            <header className="ss-db__panel-header">
              <h3><FileCode2 size={16} aria-hidden /> SQL 편집기</h3>
              <span className="ss-db__readonly"><ShieldCheck size={14} aria-hidden /> 읽기 전용</span>
            </header>
            <textarea className="ss-textarea ss-db__sql" aria-label="SQL" spellCheck={false} maxLength={16000}
              placeholder="SELECT …" value={sql} readOnly={locked}
              onChange={(event) => {
                setSql(event.target.value);
                setDraft(null);
                setError(null);
              }} />
            <div className="ss-db__editor-footer">
              <span className="ss-db__hint" role="status">
                {operation === "execute" ? "조회 실행 중…" : operation === "draft" ? "에이전트 초안 불러오는 중…"
                  : operation === "preview" ? "미리보기 SQL 검증 중…"
                  : draft ? "검증된 SQL 초안" : "한 문장의 SELECT를 검토하고 실행합니다."}
              </span>
              <Button variant="primary" busy={operation === "review"} disabled={locked || !sql.trim()}
                onClick={review}>실행 검토</Button>
            </div>
          </section>
          {error !== null && <InlineError error={error} />}
          {result?.table && <p className="ss-db__hint ss-db__confirmation-source">{result.table} 미리보기 · 최대 50행</p>}
          {result && <DbResultTable result={result.data} />}
        </div>
      </div>
      {active && confirmation && <Dialog title="SQL 실행 확인" size="lg" onClose={() => setConfirmation(null)}
        initialFocusRef={cancel} footer={<>
          <Button ref={cancel} variant="ghost" onClick={() => setConfirmation(null)}>취소</Button>
          <Button variant="primary" onClick={() => void execute()}>조회 실행</Button>
        </>}>
        <p className="ss-db__confirmation-source"><strong>데이터 소스</strong> {label}</p>
        <pre className="ss-db__confirmation-sql">{confirmation.draft.sql}</pre>
        <label className="ss-db__plan-option"><input type="checkbox" checked={includePlan}
          onChange={(event) => setIncludePlan(event.target.checked)} /> 실행 계획도 조회</label>
      </Dialog>}
      {agentHost && provider && createPortal(<DbConversation key={JSON.stringify([key, provider.id])} workspace={workspace} provider={provider}
        active={agentActive} onActivity={onActivity} db={{ sourceId: source.id, markdown,
          canSend: () => !currentOperation.current && !confirmation && !sourceChanging,
          onDraft: (id) => void loadDraft("draft", id),
        }} />, agentHost)}
    </>
  );
}

function DbConversation({ workspace, provider, active, onActivity, db }: {
  workspace: Workspace;
  provider: AgentProvider;
  active: boolean;
  onActivity: (activity: AgentActivity) => void;
  db: NonNullable<AgentChatProps["db"]>;
}) {
  const [session, setSession] = useState<string>();
  return <AgentChat workspace={workspace} provider={provider} active={active} sessionId={session}
    onSessionChange={(id) => setSession(id ?? undefined)} activeTerminal={null} onActivity={onActivity} db={db} />;
}
