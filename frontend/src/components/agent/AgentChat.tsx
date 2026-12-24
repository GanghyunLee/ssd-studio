import {
  ChatChip,
  ChatPanel,
  createHttpAgentClient,
  isSubagentActive,
  RuntimePicker,
  useRuntimeOptions,
  type AgentClient,
  type AgentEvent,
  type ClientContext,
  type PlanOpenHandler,
  type PlanRequestChangeHandler,
  type RunOptions,
  type SessionSummary,
  type ToolCallActionTarget,
  type RuntimePickerFocus,
  type RuntimeProviderSwitch,
  type UseRuntimeOptionsResult,
} from "@agent-loom/chat-ui";
import { RotateCw, Sparkles, SquareTerminal } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import type { AgentProvider, Terminal, Workspace } from "../../api";
import type { AgentActivity } from "../../state/agentActivity";
import { usePreferences } from "../../state/preferences";
import { useProjects } from "../../state/projects";
import { useStudioDeps } from "../../state/StudioContext";
import {
  excelToolResult,
  followExcelApproval,
  supportsExcelAutoApproval,
  type ExcelAutoApproval,
  type ExcelPermission,
} from "../excel/excelApproval";
import { Dialog } from "../ui/Dialog";
import { useNotify } from "../ui/Toasts";
import { AgentPlanView, type PlanViewState, type PlanViewHost } from "./AgentPlanView";
import { GatewayBudgetStatus } from "./GatewayBudgetStatus";
import { ProviderIcon } from "./ProviderIcon";
import { requireSavedGroup, TargetGroups, type TargetGroup } from "./TargetGroups";
import { SubagentStatus } from "./SubagentStatus";
import { useArtifactProposal } from "./useArtifactProposal";
import { usePinCommand } from "./usePinCommand";
import { useReviewDraft } from "./reviewTarget";

/** Tools that cannot change the repository. */
const READ_ONLY_TOOL =
  /(^|__)(terminal_list|terminal_read|artifact_list|artifact_propose|Read|Grep|Glob|LS|WebFetch|WebSearch|ToolSearch|tool_search|TodoWrite|AskUserQuestion|ExitPlanMode|delegate_task)$/;

function dbToolDraftId(event: Extract<AgentEvent, { type: "tool_call_completed" }>): string | undefined {
  if (event.is_error || !/(^|__)db_plan$/.test(event.tool_name)) return undefined;
  try {
    const payload: unknown = JSON.parse(event.content);
    if (payload && typeof payload === "object" && "draft_id" in payload &&
      typeof payload.draft_id === "string" && payload.draft_id) return payload.draft_id;
  } catch {
    return undefined;
  }
  return undefined;
}
/** Delay before re-reading the project's workspaces after a tool call outside `READ_ONLY_TOOL` completes. */
export const WORKSPACE_RELOAD_DELAY_MS = 500;

/** agent-loom API mounted per (workspace, provider) (architecture.md §4.4). */
export function agentBaseUrl(workspaceId: string, providerId: string, dev = false): string {
  return `/${dev ? "dev-agent" : "agent"}/${encodeURIComponent(workspaceId)}/${encodeURIComponent(providerId)}`;
}

/** Where chat-ui's `useRuntimeOptions` keeps a provider's model selection. */
export function runOptionsStorageKey(providerId: string): string {
  return `ssd-studio.run-options.${providerId}`;
}

export interface AgentChatProps {
  dev?: boolean;
  onPreview?: (url: string) => void;
  db?: {
    sourceId: string;
    markdown: string[];
    canSend: () => boolean;
    onDraft: (draftId: string) => void;
  };
  excel?: {
    bookId: string;
    sourceId?: string;
    headerId?: string;
    permission: ExcelPermission;
    onResult: (resultId: string, runId: string) => void;
    onAutoApprove: (approval: ExcelAutoApproval) => void;
  };
  workspace: Workspace;
  provider: AgentProvider;
  /**
   * The panel on screen. Hidden panels stay mounted (unmounting cancels the run), so a run and
   * its approval requests go on while the user looks at another conversation.
   */
  active: boolean;
  /** A run in any conversation on this workspace/provider keeps the old runtime alive. */
  runtimeBusy?: boolean;
  panelKey?: string;
  onDraftChange?: (key: string, hasDraft: boolean) => void;
  onSteeringOutstandingChange?: (key: string, outstanding: boolean) => void;
  sessionId: string | undefined;
  onSessionChange: (sessionId: string | null) => void;
  onNewConversation?: () => void;
  onOpenConversation?: (sessionId: string) => void;
  onConversationDeleted?: (sessionId: string) => void;
  onSessionList?: (sessions: readonly SessionSummary[]) => void;
  activeTerminal: Terminal | null;
  localDelegationAvailable?: boolean;
  planHost?: PlanViewHost | null;
  agentTitleRef?: RefObject<HTMLHeadingElement | null>;
  /** Latest stream state, including the outcome when it ends. */
  onActivity?: (activity: AgentActivity, title?: string) => void;
  /**
   * Provider tabs in the model picker, the only place to choose the provider. With it the picker
   * always shows (also while its options load, failed or do not exist) so the user can switch.
   */
  providerSwitch?: RuntimeProviderSwitch;
  /** The model picker's open state when the host controls it (it outlives a provider switch). */
  pickerOpen?: boolean;
  /** What gets focus when the picker opens: the selected model, provider tab or provider row. */
  pickerFocus?: RuntimePickerFocus;
  onPickerOpenChange?: (open: boolean) => void;
}

interface PickerControl {
  providers: RuntimeProviderSwitch;
  open?: boolean;
  focus?: RuntimePickerFocus;
  onOpenChange?: (open: boolean) => void;
}

/** The auth layer's 403 (`{error: {code: "forbidden"}}`), as opposed to an agent-level denial. */
async function isForbidden(response: Response): Promise<boolean> {
  try {
    const body = (await response.clone().json()) as { error?: { code?: unknown } } | null;
    return body?.error?.code === "forbidden";
  } catch {
    return false;
  }
}

/** Each stream owns its waits and outcome. A late close after cancellation cannot update a newer run. */
async function* trackStream(
  events: AsyncIterable<AgentEvent>,
  signal: AbortSignal | undefined,
  publish: (status: AgentActivity) => void,
): AsyncGenerator<AgentEvent> {
  const waits = new Set<string>();
  let ended = false;
  const finish = (status: "completed" | "failed" | "cancelled") => {
    if (ended) return;
    ended = true;
    publish(status);
  };
  const cancel = () => finish("cancelled");
  if (signal?.aborted) return;
  signal?.addEventListener("abort", cancel);
  publish("running");
  try {
    for await (const event of events) {
      if (ended) return;
      switch (event.type) {
        case "tool_approval_requested":
        case "user_input_requested":
          waits.add(`${event.type}:${event.request_id}`);
          publish("awaiting_user");
          break;
        case "tool_approval_resolved":
        case "user_input_resolved": {
          const request = event.type === "tool_approval_resolved" ? "tool_approval_requested" : "user_input_requested";
          waits.delete(`${request}:${event.request_id}`);
          if (!waits.size) publish("running");
          break;
        }
        case "run_completed":
          finish("completed");
          break;
        case "run_failed":
          finish("failed");
          break;
        case "run_cancelled":
          finish("cancelled");
          break;
      }
      yield event;
    }
  } finally {
    signal?.removeEventListener("abort", cancel);
    // EOF or transport error without a terminal event.
    finish("failed");
  }
}

const asText = (value: unknown) => (typeof value === "string" ? value : undefined);
const asFlag = (value: unknown) => (typeof value === "boolean" ? value : undefined);

function readDelegation(result: string | null, codexParent: boolean) {
  if (result === null) return null;
  try {
    const value = JSON.parse(result) as {
      child_session_id?: unknown;
      run_status?: unknown;
      status?: unknown;
      target?: unknown;
    } | null;
    const id = value?.child_session_id;
    if (typeof id !== "string" || !/^[a-zA-Z0-9_-]{1,128}$/.test(id)) return null;
    const target = asText(value?.target);
    const codexChild = codexParent && !target;
    const status = value?.run_status === "cancelled" ? "취소됨"
      : value?.run_status === "failed" ? "실행 실패"
      : value?.status === "failed" ? "실패"
      : value?.status === "passed" ? "통과"
      : codexChild ? "완료" : "완료 · 검증 근거 없음";
    const source = codexChild ? "Studio Codex" : target;
    const label = source ? `${source} · ${status}` : status;
    return { id, label };
  } catch {
    return null;
  }
}

/**
 * How each saved run option is read; `undefined` means not chosen. Every `RunOptions` field must
 * be here (a field chat-ui adds fails to compile until it is), and the fields compared below come
 * from the same map. Mapped over `Required<RunOptions>` rather than with `-?` so that
 * `RUN_OPTION_READERS[field]` keeps its per-field type for a generic `field`.
 */
type RunOptionReaders = { [K in keyof Required<RunOptions>]: (value: unknown) => RunOptions[K] | undefined };
const RUN_OPTION_READERS: RunOptionReaders = {
  model: asText,
  effort: asText,
  permission_mode: asText,
  auth: asText,
  fast: asFlag,
  thinking: asFlag,
};
const RUN_OPTION_FIELDS = Object.keys(RUN_OPTION_READERS) as readonly (keyof RunOptions)[];

function readRunOption<K extends keyof RunOptions>(target: Partial<RunOptions>, field: K, value: unknown): void {
  target[field] = RUN_OPTION_READERS[field](value);
}

/**
 * The saved selection as a complete patch (unset fields `undefined`), read like chat-ui does:
 * anything unreadable or malformed counts as not chosen, and so does `null` (chat-ui also treats
 * a `null` field as not chosen).
 */
function readStoredRunOptions(storageKey: string): Partial<RunOptions> {
  let parsed: Record<string, unknown> = {};
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(storageKey) ?? "null");
    if (typeof value === "object" && value !== null && !Array.isArray(value)) parsed = value as Record<string, unknown>;
  } catch {
    // Unreadable: nothing chosen.
  }
  const stored: Partial<RunOptions> = {};
  for (const field of RUN_OPTION_FIELDS) readRunOption(stored, field, parsed[field]);
  return stored;
}

function sameSelection(a: Partial<RunOptions>, b: Partial<RunOptions>): boolean {
  return RUN_OPTION_FIELDS.every((field) => (a[field] ?? null) === (b[field] ?? null));
}

/**
 * Model picker. With provider tabs it always shows (loading, failed and option-less states
 * included). Without them: its loading/failed chip, or nothing when the provider takes no options.
 */
function runtimeActions(runtime: UseRuntimeOptionsResult, picker: PickerControl | null): ReactNode {
  if (picker) {
    return (
      <RuntimePicker
        catalog={runtime.catalog}
        status={runtime.status}
        error={runtime.error}
        onRetry={runtime.reload}
        onRefresh={runtime.refresh}
        refreshing={runtime.refreshing}
        options={runtime.options}
        onChange={runtime.setOptions}
        // Opening re-reads the options (login state), but not while the first load is in flight
        // (a panel shown by a provider switch opens as it mounts) nor after a failure: there the
        // dialog shows why, with its own retry.
        onOpen={runtime.status === "ready" || runtime.status === "unsupported" ? runtime.reload : undefined}
        providers={picker.providers}
        open={picker.open}
        onOpenChange={picker.onOpenChange}
        focusOnOpen={picker.focus}
      />
    );
  }
  if (runtime.status === "ready" && runtime.catalog) {
    return (
      <RuntimePicker
        catalog={runtime.catalog}
        options={runtime.options}
        onChange={runtime.setOptions}
        onOpen={runtime.reload}
        onRefresh={runtime.refresh}
        refreshing={runtime.refreshing}
      />
    );
  }
  if (runtime.status === "loading") {
    return (
      <ChatChip icon={<Sparkles size={14} aria-hidden />} disabled onClick={() => {}}>
        모델 설정 불러오는 중…
      </ChatChip>
    );
  }
  if (runtime.status === "error") {
    return (
      <ChatChip
        className="alc-chip--warning"
        icon={<RotateCw size={14} aria-hidden />}
        title={runtime.error?.message}
        onClick={runtime.refresh}
      >
        모델 설정을 불러오지 못했어요 · 다시 시도
      </ChatChip>
    );
  }
  return undefined;
}

/**
 * chat-ui `ChatPanel` bound to one conversation. The workspace and provider determine its API mount.
 */
export function AgentChat({
  dev = false,
  onPreview,
  db,
  excel,
  workspace,
  provider,
  runtimeBusy = false,
  active,
  panelKey,
  onDraftChange,
  onSteeringOutstandingChange,
  sessionId,
  onSessionChange,
  onNewConversation,
  onOpenConversation,
  onConversationDeleted,
  onSessionList,
  activeTerminal: selectedTerminal,
  localDelegationAvailable = false,
  planHost: workspacePlanHost,
  agentTitleRef,
  onActivity,
  providerSwitch,
  pickerOpen,
  pickerFocus,
  onPickerOpenChange,
}: AgentChatProps) {
  const isDb = Boolean(db);
  const isExcel = Boolean(excel);
  const isolated = isDb || isExcel;
  const activeTerminal = !isolated && selectedTerminal?.vm_id == null &&
    (!dev || selectedTerminal?.artifact_id == null) ? selectedTerminal : null;
  const baseUrl = isolated
    ? `/${isDb ? "db" : "excel"}-agent/${encodeURIComponent(workspace.id)}/${encodeURIComponent(provider.id)}`
    : agentBaseUrl(workspace.id, provider.id, dev);
  const { fetch: fetchOverride, session } = useStudioDeps();
  const { resolvedTheme } = usePreferences();
  const isCodex = provider.kind === "codex";
  const pinnedModel = isolated
    ? provider.kind === "claude" ? "claude-haiku-5-5" : isCodex ? "gpt-6.2-sol" : undefined
    : undefined;
  const planHost = isCodex || isDb ? null : workspacePlanHost;
  const [preview, setPreview] = useState<PlanViewState | null>(null);
  const [child, setChild] = useState<{
    id: string;
    label: string;
    parentId: string | null;
    running: boolean;
  } | null>(null);
  const [allowLocalDelegation, setAllowLocalDelegation] = useState(false);
  const [targetGroup, setTargetGroup] = useState<TargetGroup | null>(null);
  const [composerReady, setComposerReady] = useState(false);
  const planViewRef = useRef<HTMLElement>(null);

  const openPlan = useCallback<PlanOpenHandler>((target, opener) => {
    planHost?.reveal?.();
    setPreview({ target, openedBy: { button: opener } });
    return true;
  }, [planHost]);

  useLayoutEffect(() => {
    if (active && planHost?.covered) setPreview(null);
  }, [active, planHost?.covered]);

  const handlePlanRequestChange = useCallback<PlanRequestChangeHandler>((target) => {
    setPreview((current) => {
      if (!current || current.target.sessionId !== target.sessionId) return current;
      const previous = current.target;
      if (previous.source !== "request" || previous.runId !== target.runId) return current;
      if (previous.requestId === target.requestId) return { ...current, target };
      if (previous.status === "rejected" && target.status === "pending") return { target, openedBy: null };
      return current;
    });
  }, []);

  const restorePlanFocus = useCallback((opener?: HTMLButtonElement) => {
    const title = agentTitleRef?.current;
    if (opener?.isConnected && !opener.closest("[hidden]")) opener.focus({ preventScroll: true });
    else if (title?.isConnected && !title.closest("[hidden]")) title.focus({ preventScroll: true });
    else planHost?.focusAgentToggle();
  }, [agentTitleRef, planHost]);

  const closePlan = () => {
    setPreview(null);
    restorePlanFocus(preview?.openedBy?.button);
  };

  useLayoutEffect(() => {
    if (!preview || preview.target.sessionId === (sessionId ?? null)) return;
    const view = planViewRef.current;
    if (view?.contains(view.ownerDocument.activeElement)) restorePlanFocus();
    setPreview(null);
  }, [preview, sessionId, restorePlanFocus]);

  const onActivityRef = useRef(onActivity);
  const onSessionListRef = useRef(onSessionList);
  const runTitle = useRef<string | undefined>(undefined);
  useLayoutEffect(() => {
    onActivityRef.current = onActivity;
    return () => { onActivityRef.current = undefined; };
  }, [onActivity]);
  useLayoutEffect(() => {
    onSessionListRef.current = onSessionList;
  }, [onSessionList]);

  const currentRun = useRef<{
    session: string;
    id?: string;
    handledCalls?: Set<string>;
    confirmedMode?: string;
    requestedMode?: string;
    changes: Promise<void>;
  } | null>(null);
  const excelApproval = useRef<{
    bookId: string;
    sessionId?: string;
    approve: (approval: ExcelAutoApproval) => void;
  } | null>(null);
  const autoApprovedRuns = useRef(new Set<string>());
  const notify = useNotify();
  const fetchAgent = useMemo(() => {
    const baseFetch = fetchOverride ?? ((input: RequestInfo | URL, init?: RequestInit) => globalThis.fetch(input, init));
    // A 401/403 from the agent mount comes from the same session check as the REST API
    // (`auth.protect`), so it means the same thing: the browser session is over.
    const fetchWithSession: typeof fetch = async (input, init) => {
      const response = await baseFetch(input, init);
      if (response.status === 401) session.expire("expired");
      else if (response.status === 403 && (await isForbidden(response))) session.expire("forbidden");
      return response;
    };
    return fetchWithSession;
  }, [fetchOverride, session]);
  const client = useMemo<AgentClient>(() => {
    const { compact, ...base } = createHttpAgentClient({
      baseUrl,
      fetch: fetchAgent,
    });
    const publish = (status: AgentActivity) => {
      if (status === "completed" || status === "cancelled" || status === "failed") currentRun.current = null;
      onActivityRef.current?.(status, runTitle.current);
    };
    // The spread keeps `decideToolApproval` and `respondToUserInput`: with them chat-ui shows
    // approval, question and plan cards and sends `tool_approvals`/`user_input` with each message.
    const client: AgentClient = {
      ...base,
      // Keep the panel even if the user switches away before the first session is ready.
      async createSession(signal) {
        runTitle.current = undefined;
        const cancel = () => publish("cancelled");
        signal?.addEventListener("abort", cancel);
        publish("running");
        try {
          return await base.createSession(signal);
        } catch (error) {
          if (!signal?.aborted) publish("failed");
          throw error;
        } finally {
          signal?.removeEventListener("abort", cancel);
        }
      },
      sendMessage(id, input, signal) {
        runTitle.current = input.content.trim().split(/\r\n?|\n/, 1)[0]?.trim().slice(0, 100) ||
          (input.images?.length ? "이미지 " + input.images.length + "장" : undefined);
        // Keep an implicit choice unset so rollback follows the provider's default.
        currentRun.current = {
          session: id, confirmedMode: input.options?.permission_mode ?? undefined, changes: Promise.resolve(),
          ...(isolated && { handledCalls: new Set<string>() }),
        };
        const approval = excelApproval.current;
        excelApproval.current = null;
        const events = base.sendMessage(id, input, signal);
        const eligible = approval && (!approval.sessionId || approval.sessionId === id) &&
          input.clientContext?.excel_book_id === approval.bookId;
        const stream = eligible ? followExcelApproval(events, signal, id, (resultId, runId) => {
          const key = JSON.stringify([id, runId]);
          if (autoApprovedRuns.current.has(key)) return;
          autoApprovedRuns.current.add(key);
          approval.approve({ bookId: approval.bookId, resultId, sessionId: id, runId });
        }) : events;
        return trackStream(stream, signal, publish);
      },
    };
    // Isolated conversations are bound to the workbook or source selected by the workspace.
    if (isolated) delete client.listSessions;
    if (isDb) {
      delete client.steer;
      delete client.decideToolApproval;
      delete client.respondToUserInput;
    }
    const getRuntime = base.getRuntime;
    if (isolated && getRuntime) {
      client.getRuntime = async (signal) => {
        const info = await getRuntime(signal);
        const { catalog } = info;
        if (!catalog) return info;
        return {
          ...info,
          catalog: {
            ...catalog,
            models: pinnedModel ? catalog.models.filter((model) => model.id === pinnedModel) : catalog.models,
            ...(pinnedModel && { model_discovery: [] }),
            permission_modes: [],
            defaults: {
              ...catalog.defaults,
              ...(pinnedModel && { model: pinnedModel }),
              permission_mode: null,
            },
          },
        };
      };
    }
    if (!isolated && compact) {
      client.compact = (id, input, signal) => trackStream(compact(id, input, signal), signal, publish);
    }
    const resumeRun = base.resumeRun;
    if (resumeRun) {
      client.resumeRun = (id, runId, input, signal) => {
        if (isolated) currentRun.current = { session: id, id: runId, handledCalls: new Set(), changes: Promise.resolve() };
        return trackStream(resumeRun(id, runId, input, signal), signal, publish);
      };
    }
    const listSessions = base.listSessions;
    if (!isolated && listSessions) {
      client.listSessions = async (signal) => {
        const list = await listSessions(signal);
        if (!signal?.aborted && Array.isArray(list?.sessions)) onSessionListRef.current?.(list.sessions);
        return list;
      };
    }
    return client;
  }, [fetchAgent, baseUrl, isolated, isDb, pinnedModel]);

  const storageKey = runOptionsStorageKey(dev ? `dev.${provider.id}` : isolated ? `${isDb ? "db" : "excel"}.${provider.id}` : provider.id);
  const runtime = useRuntimeOptions({ client, storageKey });
  const { reload, selection, setOptions } = runtime;

  // Settings reloads the provider list even when only YAML contents changed. Model discovery
  // refreshes existing IDs only. A full runtime read also picks up added/removed IDs and defaults.
  const loadedProvider = useRef<AgentProvider | null>(provider);
  useEffect(() => {
    if (provider.kind !== "local") return;
    if (!active || (runtime.refreshing && runtime.catalog?.model_discovery?.length)) {
      loadedProvider.current = null;
    } else if (loadedProvider.current !== provider && !runtimeBusy && !runtime.refreshing) {
      loadedProvider.current = provider;
      reload();
    }
  }, [provider, active, runtimeBusy, runtime.refreshing, runtime.catalog?.model_discovery?.length, reload]);

  const lastCatalog = useRef(runtime.catalog);
  useLayoutEffect(() => {
    const next = runtime.catalog;
    if (provider.kind !== "local" || !active || !next || next === lastCatalog.current) return;
    const previous = lastCatalog.current;
    lastCatalog.current = next;
    const oldDefault = previous?.defaults.model;
    const removed = selection.model && !next.models.some((model) => model.id === selection.model);
    const followedDefault = oldDefault && oldDefault !== next.defaults.model &&
      (!selection.model || selection.model === oldDefault);
    if (removed || followedDefault) {
      setOptions({ model: undefined, effort: undefined, thinking: undefined, fast: undefined });
    }
  }, [active, provider.kind, runtime.catalog, selection, setOptions]);

  // Coming back to the window picks up login and provider setting changes (the visible panel).
  useEffect(() => {
    if (!active) return undefined;
    window.addEventListener("focus", reload);
    return () => window.removeEventListener("focus", reload);
  }, [active, reload]);

  // Another panel of the same provider may have changed the model while this one was hidden.
  const selectionRef = useRef(selection);
  useEffect(() => {
    selectionRef.current = selection;
  });
  useEffect(() => {
    if (!active) return;
    const stored = readStoredRunOptions(storageKey);
    // A different conversation's saved choice does not describe this live Claude run.
    if (provider.kind === "claude" && currentRun.current) stored.permission_mode = selectionRef.current.permission_mode;
    if (!sameSelection(stored, selectionRef.current)) setOptions(stored);
  }, [active, storageKey, setOptions, provider.kind]);

  // Keep the selection when the first message creates this conversation.
  const previousSession = useRef(sessionId);
  useLayoutEffect(() => {
    if (previousSession.current && previousSession.current !== sessionId) setTargetGroup(null);
    previousSession.current = sessionId;
  }, [sessionId]);
  useLayoutEffect(() => setTargetGroup(null), [workspace.id, provider.id]);

  // Read at send time: what the user is looking at right now.
  const context = useRef<ClientContext>({});
  useLayoutEffect(() => {
    context.current = {
      active_workspace_id: workspace.id,
      active_terminal_id: targetGroup ? null : activeTerminal?.id ?? null,
      ...(targetGroup && { target_group: targetGroup }),
    };
  });
  const showLocalDelegation = !isolated && !targetGroup && isCodex && localDelegationAvailable && runtime.options.permission_mode !== "plan";
  const getClientContext = useCallback(() => {
    if (db) return {
      db_source_id: db.sourceId,
      ...(db.markdown.length > 0 && { db_markdown: [...db.markdown] }),
    };
    if (excel) return {
      excel_book_id: excel.bookId,
      ...(excel.sourceId ? { excel_source_id: excel.sourceId }
        : excel.headerId ? { excel_header_id: excel.headerId } : {}),
    };
    if (targetGroup) requireSavedGroup(workspace.id, targetGroup);
    setAllowLocalDelegation(false);
    return showLocalDelegation && allowLocalDelegation
      ? { ...context.current, allow_local_delegation: true }
      : context.current;
  }, [db, excel, showLocalDelegation, allowLocalDelegation, targetGroup, workspace.id]);
  useEffect(() => {
    setAllowLocalDelegation(false);
  }, [showLocalDelegation, sessionId]);

  // Terminal and artifact lists already follow the events socket (`terminals_changed`, ...).
  // Git state has no event, and a shell command or `terminal_run` may have switched the branch or
  // added a worktree, so the project's workspaces are re-read after such tool calls.
  const { reloadWorkspaces } = useProjects();
  const projectId = workspace.project_id;
  const draft = useReviewDraft(workspace, provider, sessionId, !isolated && active && !child && !preview, panelKey, onDraftChange, dev);
  const { setReady: setDraftReady } = draft;
  const handleComposerReady = useCallback((ready: boolean) => {
    setDraftReady(ready);
    setComposerReady(ready);
  }, [setDraftReady]);
  const handleSteeringOutstandingChange = useCallback((outstanding: boolean) => {
    if (panelKey) onSteeringOutstandingChange?.(panelKey, outstanding);
  }, [panelKey, onSteeringOutstandingChange]);
  const { onToolCompleted, actionFor, cards, dialog: artifactDialog } = useArtifactProposal(projectId, sessionId);
  const applyPermissionMode = useCallback((mode: string) => {
    const run = currentRun.current;
    if (isolated || provider.kind !== "claude" || !run) return;
    const runningMode = run.confirmedMode ?? runtime.catalog?.defaults.permission_mode;
    if (mode === "plan" || runningMode === "plan" ||
      mode === "bypassPermissions" || runningMode === "bypassPermissions") {
      run.requestedMode = undefined;
      notify.info("선택한 권한 모드는 다음 요청부터 적용됩니다.");
      return;
    }
    run.requestedMode = mode;
    if (!run.id) return; // run_started supplies the ID for a message still starting up.
    const url = `${baseUrl}/api/sessions/${encodeURIComponent(run.session)}/runs/${encodeURIComponent(run.id)}/permission-mode`;
    // Serialize rapid selections. Only a direct picker action changes a live run.
    run.changes = run.changes.then(async () => {
      if (currentRun.current !== run || run.requestedMode !== mode) return;
      try {
        const response = await fetchAgent(url, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode }),
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        run.confirmedMode = mode;
      } catch {
        if (currentRun.current === run && run.requestedMode === mode) {
          setOptions({ permission_mode: run.confirmedMode });
          notify.info("Claude 권한 변경을 확인하지 못해 마지막으로 확인한 권한을 표시합니다. 다시 시도해 주세요.");
        }
      } finally {
        if (run.requestedMode === mode) run.requestedMode = undefined;
      }
    });
  }, [isolated, provider.kind, baseUrl, fetchAgent, notify, setOptions, runtime.catalog]);

  function changeOptions(patch: Partial<RunOptions>) {
    setOptions(patch);
    if (patch.permission_mode) applyPermissionMode(patch.permission_mode);
  }
  const reloadTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (reloadTimer.current) clearTimeout(reloadTimer.current);
    },
    [],
  );
  const handleEvent = useCallback(
    (event: AgentEvent) => {
      switch (event.type) {
        case "run_started":
          if (isolated && (currentRun.current?.session !== event.session_id ||
            (currentRun.current.id && currentRun.current.id !== event.run_id))) return;
          if (currentRun.current?.session !== event.session_id) {
            currentRun.current = {
              session: event.session_id, id: event.run_id,
              confirmedMode: selection.permission_mode ?? undefined, changes: Promise.resolve(),
            };
          } else {
            currentRun.current.id = event.run_id;
            if (isolated) currentRun.current.handledCalls ??= new Set();
            if (currentRun.current.requestedMode) applyPermissionMode(currentRun.current.requestedMode);
          }
          return;
        case "run_completed":
        case "run_failed":
        case "run_cancelled":
          currentRun.current = null;
          setChild((current) => current?.running ? { ...current, running: false } : current);
          return;
        case "subagent_updated":
          if (!isSubagentActive(event.subagent)) {
            setChild((current) => current?.running && current.id === event.subagent.id
              ? { ...current, running: false }
              : current);
          }
          return;
        case "tool_call_completed":
          if (isolated) {
            const run = currentRun.current;
            if (run?.id !== event.run_id || !run.handledCalls || run.handledCalls.has(event.call_id)) return;
            run.handledCalls.add(event.call_id);
            if (db) {
              const draftId = dbToolDraftId(event);
              if (draftId) db.onDraft(draftId);
            } else if (excel) {
              const result = excelToolResult(event);
              if (result) excel.onResult(result.resultId, event.run_id);
            }
            return;
          }
          if (dev && /^(?:mcp__host__)?preview_open$/.test(event.tool_name)) {
            const run = currentRun.current;
            if (!active || event.is_error || !run || run.id !== event.run_id) return;
            const calls = run.handledCalls ??= new Set();
            if (calls.has(event.call_id)) return;
            calls.add(event.call_id);
            try {
              const payload = JSON.parse(event.content);
              if (payload?.status === "requested" && typeof payload.url === "string") onPreview?.(payload.url);
            } catch {
              // An incomplete tool result cannot provide an address suggestion.
            }
            return;
          }
          if (!dev) onToolCompleted(event, currentRun.current?.session ?? null);
          if (READ_ONLY_TOOL.test(event.tool_name)) return;
          if (reloadTimer.current) clearTimeout(reloadTimer.current);
          reloadTimer.current = setTimeout(() => reloadWorkspaces(projectId), WORKSPACE_RELOAD_DELAY_MS);
          return;
        default:
          return;
      }
    },
    [db, excel, dev, active, onPreview, isolated, reloadWorkspaces, projectId, onToolCompleted, applyPermissionMode, selection.permission_mode],
  );

  // "고정" buttons on agent command calls (architecture.md §9.4).
  const pin = usePinCommand(projectId);
  const getToolCallActions = useCallback((call: ToolCallActionTarget) => {
    if (call.toolName === "delegate_task") {
      const result = readDelegation(call.result, isCodex);
      if (result) return [{
        id: "open-delegation",
        label: `자식 실행 기록 · ${result.label}`,
        onSelect: () => setChild({ ...result, parentId: call.sessionId, running: false }),
      }];
    }
    return actionFor(call) ?? pin.getToolCallActions(call);
  }, [actionFor, isCodex, pin.getToolCallActions]);

  useEffect(() => {
    if (!active || (child && child.parentId !== sessionId)) setChild(null);
  }, [active, child, sessionId]);

  // Plan approval switches the run's permission mode; the next turn starts in that mode too.
  const handlePermissionModeChange = useCallback(
    (mode: string) => {
      const run = currentRun.current;
      if (run) run.confirmedMode = mode;
      if (!run?.requestedMode || run.requestedMode === mode) setOptions({ permission_mode: mode });
    },
    [setOptions],
  );

  const model = runtime.catalog?.models.find((item) => item.id === runtime.options.model);

  return (
    <>
      <ChatPanel
        client={client}
        reconnect={isCodex}
        requestPopups
        showTodos={false}
        steering={isDb ? undefined : runtime.steering}
        onSteeringOutstandingChange={handleSteeringOutstandingChange}
        renderUserMarkdown
        allowImagePaste={!isolated}
        composerDraft={isolated ? undefined : draft.composerDraft}
        onComposerReadyChange={handleComposerReady}
        sessionId={sessionId}
        onSessionChange={onSessionChange}
        onNewConversation={onNewConversation}
        onOpenConversation={onOpenConversation}
        onConversationDeleted={onConversationDeleted}
        onEvent={handleEvent}
        title={`${provider.label} 에이전트`}
        titleIcon={provider.kind === "claude" || provider.kind === "codex" ? <ProviderIcon kind={provider.kind} /> : undefined}
        placeholder={db ? "예를 들어 월별 매출 합계를 조회하는 SQL을 작성해 줘" : excel ? "예: 지역별 매출 합계를 막대 차트로 보여 줘" :
          "에이전트에게 요청 · 표·Markdown·이미지 붙여넣기 · / 명령 · Enter 전송, Shift+Enter 줄바꿈"}
        theme={resolvedTheme}
        className="ss-chat"
        contextWindow={model?.context_window ?? undefined}
        modelId={runtime.options.model ?? (runtime.status === "unsupported" ? null : runtime.selection.model)}
        getRunOptions={isolated ? () => {
          excelApproval.current = null;
          if (db && !db.canSend()) throw new Error("SQL 검토 또는 실행이 끝난 뒤 다시 시도하세요.");
          if (pinnedModel && (runtime.status !== "ready" ||
            !runtime.catalog?.models.some((item) => item.id === pinnedModel && item.available !== false))) {
            throw new Error(`${provider.label}에서 ${pinnedModel}을 확인한 뒤 다시 시도하세요.`);
          }
          const options = { ...(runtime.requestOptions() ?? runtime.options), permission_mode: null };
          if (pinnedModel) options.model = pinnedModel;
          if (excel?.permission === "auto" && supportsExcelAutoApproval(provider.kind)) {
            excelApproval.current = { bookId: excel.bookId, sessionId, approve: excel.onAutoApprove };
          }
          return options;
        } : isCodex
          ? () => {
            const requested = runtime.requestOptions() ?? runtime.options;
            return { ...requested, model: requested.model ?? runtime.catalog?.defaults.model ?? "gpt-6.2-sol" };
          }
          : runtime.requestOptions}
        getClientContext={getClientContext}
        composerToolbar={!isolated &&
          <>
            {active && provider.kind === "claude" && provider.available && <GatewayBudgetStatus />}
            {!dev && <TargetGroups key={workspace.id} workspaceId={workspace.id} selected={targetGroup}
              onChange={setTargetGroup} disabled={!composerReady} />}
            {!targetGroup && activeTerminal && (
              <ChatChip
                icon={<SquareTerminal size={14} aria-hidden />}
                title={`에이전트는 지금 보고 있는 터미널(${activeTerminal.title})을 함께 전달받습니다`}
              >
                {activeTerminal.title}
              </ChatChip>
            )}
            {showLocalDelegation && (
              <label className="ss-agent-local-delegation" title="사용할 Local LLM의 ID 또는 이름을 메시지에 적으세요. 실행 전 승인 카드가 표시됩니다.">
                <input
                  type="checkbox"
                  checked={allowLocalDelegation}
                  disabled={!composerReady}
                  onChange={(event) => setAllowLocalDelegation(event.currentTarget.checked)}
                />
                이 메시지의 Local LLM 위임 허용
              </label>
            )}
          </>
        }
        composerActions={runtimeActions(
          { ...runtime, setOptions: changeOptions },
          providerSwitch
            ? { providers: providerSwitch, open: pickerOpen, focus: pickerFocus, onOpenChange: onPickerOpenChange }
            : null,
        )}
        getToolCallActions={isolated ? undefined : getToolCallActions}
        reloadHistoryOnCancel={provider.kind === "local" || provider.kind === "claude" || isCodex}
        onOpenPlan={planHost ? openPlan : undefined}
        onPlanRequestChange={planHost ? handlePlanRequestChange : undefined}
        onPermissionModeChange={handlePermissionModeChange}
        renderSubagents={(subagents) => (
          <SubagentStatus
            key={sessionId}
            subagents={subagents}
            onOpenTranscript={(id, label, running) => setChild({ id, label, running, parentId: sessionId ?? null })}
          />
        )}
      />
      {cards}
      {pin.dialog}
      {active && artifactDialog}
      {active && child && child.parentId === sessionId && (
        <Dialog
          title={`자식 실행 기록 · ${child.label}`}
          size="lg"
          className="ss-agent-delegation"
          onClose={() => setChild(null)}
        >
          <ChatPanel
            key={`${child.id}:${child.running}`}
            client={client}
            sessionId={child.id}
            theme={resolvedTheme}
            showTodos={false}
            readOnly
            renderUserMarkdown
          />
        </Dialog>
      )}
      {planHost && preview && createPortal(
        <AgentPlanView ref={planViewRef} preview={preview} hidden={!active} theme={resolvedTheme} onClose={closePlan} />,
        planHost.container,
      )}
    </>
  );
}
