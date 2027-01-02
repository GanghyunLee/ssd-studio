import {
  ChatChip,
  ChatPanel,
  createHttpAgentClient,
  GoalDraftToggle,
  isSubagentActive,
  type AgentEvent,
  type ClientContext,
  type PlanOpenHandler,
  type PlanRequestChangeHandler,
  type RunOptions,
  type SessionSummary,
  type Subagent,
  type ToolCallActionTarget,
  type RuntimePickerFocus,
  type RuntimeProviderSwitch,
} from "@agent-loom/chat-ui";
import { Monitor, SquareTerminal, X } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";
import { createPortal } from "react-dom";
import type { AgentProvider, Terminal, Workspace } from "../../api";
import { workspaceImageUrl } from "../../api/studio";
import type { AgentActivity } from "../../state/agentActivity";
import { usePreferences } from "../../state/preferences";
import { useProjects } from "../../state/projects";
import { useApi } from "../../state/StudioContext";
import { usePcTargets } from "../../state/selection";
import {
  excelToolResult,
  supportsExcelAutoApproval,
  type ExcelAutoApproval,
  type ExcelPermission,
  type ExcelToolResult,
} from "../excel/excelApproval";
import { IconButton } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { useNotify } from "../ui/Toasts";
import { useAgentCompletions } from "./AgentCompletions";
import { AgentPlanView, type PlanViewState, type PlanViewHost } from "./AgentPlanView";
import { GatewayBudgetStatus } from "./GatewayBudgetStatus";
import { SubscriptionUsageStatus } from "./SubscriptionUsageStatus";
import { ProviderIcon } from "./ProviderIcon";
import { requireSavedGroup, TargetGroups, type TargetGroup } from "./TargetGroups";
import { SubagentProgress } from "./SubagentStatus";
import { useArtifactProposal } from "./useArtifactProposal";
import { usePinCommand } from "./usePinCommand";
import { useStudioDraft } from "./StudioAgentPanel";
import { useReviewDraft } from "./reviewTarget";
import { useAgentChatClient, useAgentFetch } from "./useAgentChatClient";
import { matchesCheckout } from "./useWorktreeContinuation";
import { worktreeCommand } from "./worktreeCommand";
import { useSubagentLimit } from "./SubagentLimit";
import { runOptionsStorageKey, useAgentRuntime, useRuntimeActions } from "./useAgentRuntime";

export { runOptionsStorageKey };

function isTeamRequest(content: string) {
  const request = content.trimStart();
  return /^@team(?:\s|$)/.test(request) ||
    /^(?:(?:에이전트 )?팀을 (?:구성해서|만들어서)|form an agent team to|create a team of agents to)\s+\S/i.test(request);
}

/** Tools that cannot change the repository. */
const READ_ONLY_TOOL =
  /(^|__)(terminal_list|terminal_read|artifact_list|artifact_propose|Read|Grep|Glob|LS|WebFetch|WebSearch|ToolSearch|tool_search|TodoWrite|AskUserQuestion|ExitPlanMode|delegate_task)$/;

export interface ColumnCandidates {
  column_names: { table: string; column: string }[];
  truncated: boolean;
}

function dbToolResult(event: Extract<AgentEvent, { type: "tool_call_completed" }>, db: NonNullable<AgentChatProps["db"]>) {
  if (event.is_error || !/(^|__)db_plan$/.test(event.tool_name)) return;
  let payload;
  try {
    payload = JSON.parse(event.content);
  } catch {
    return;
  }
  if (typeof payload?.draft_id === "string" && payload.draft_id) db.onDraft(payload.draft_id);
  else if (Array.isArray(payload?.column_names) && payload.column_names.length <= 100 &&
    payload.column_names.every((item: ColumnCandidates["column_names"][number]) =>
      typeof item?.table === "string" && item.table && typeof item.column === "string" && item.column)) {
    db.onColumns?.(payload);
  }
}

/** Delay before re-reading the project's workspaces after a tool call outside `READ_ONLY_TOOL` completes. */
export const WORKSPACE_RELOAD_DELAY_MS = 500;

/** agent-loom API mounted per (workspace, provider) (architecture.md §4.4). */
export function agentBaseUrl(workspaceId: string, providerId: string, dev = false): string {
  return `/${dev ? "dev-agent" : "agent"}/${encodeURIComponent(workspaceId)}/${encodeURIComponent(providerId)}`;
}

export interface AgentChatProps {
  transferring?: boolean;
  onWorktree?: (target: Workspace, session: string, run: string) => void;
  dev?: boolean;
  onPreview?: (url: string) => void;
  db?: {
    sourceId: string;
    markdown: string[];
    canSend: () => boolean;
    onDraft: (draftId: string) => void;
    onColumns?: (value: ColumnCandidates) => void;
  };
  excel?: {
    bookId: string;
    shareValues?: boolean;
    historyBlocked?: boolean;
    checkHistory?: () => void;
    sourceId?: string;
    scopeId: string;
    permission: ExcelPermission;
    updating?: boolean;
    onResult: (result: ExcelToolResult, runId: string) => void;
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
  draftLimit?: number;
  onDraftLimitChange?: (value: number) => void;
  claudePlanChoice?: { enabled: boolean; onChange: (enabled: boolean) => void };
  onDraftChange?: (key: string, hasDraft: boolean) => void;
  onImageDraftChange?: (key: string, attached: boolean) => void;
  onSteeringOutstandingChange?: (key: string, outstanding: boolean) => void;
  onDiscoveryChange?: (key: string, pending: boolean) => void;
  onRunRecoveryChange?: (key: string, recovering: boolean) => void;
  sessionId: string | undefined;
  onSessionChange: (sessionId: string | null) => void;
  onNewConversation?: () => void;
  onOpenConversation?: (sessionId: string) => void;
  onConversationDeleted?: (sessionId: string) => void;
  onSessionListStart?: () => (sessions: readonly SessionSummary[]) => void;
  activeTerminal: Terminal | null;
  autoDelegate?: boolean;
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

function readDelegation(result: string | null) {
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
    const target = typeof value?.target === "string" ? value.target : undefined;
    // A saved call may belong to a different provider. Only show its recorded target.
    const status = value?.run_status === "cancelled" ? "취소됨"
      : value?.run_status === "failed" ? "실행 실패"
      : value?.status === "failed" ? "실패"
      : value?.status === "passed" ? "통과"
      : target ? "완료 · 검증 근거 없음" : "완료";
    const label = target ? `${target} · ${status}` : status;
    return { id, label };
  } catch {
    return null;
  }
}

/**
 * chat-ui `ChatPanel` bound to one conversation. The workspace and provider determine its API mount.
 */
export function AgentChat({
  transferring = false,
  onWorktree,
  dev = false,
  onPreview,
  db,
  excel,
  workspace,
  provider,
  runtimeBusy = false,
  active,
  panelKey,
  draftLimit,
  onDraftLimitChange,
  claudePlanChoice,
  onDraftChange,
  onImageDraftChange,
  onSteeringOutstandingChange,
  onRunRecoveryChange,
  onDiscoveryChange,
  sessionId,
  onSessionChange,
  onNewConversation,
  onOpenConversation,
  onConversationDeleted,
  onSessionListStart,
  activeTerminal: selectedTerminal,
  autoDelegate = true,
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
  const isolatedDraft = useStudioDraft();
  const activeTerminal = !isolated && selectedTerminal?.vm_id == null &&
    (!dev || selectedTerminal?.artifact_id == null) ? selectedTerminal : null;
  const baseUrl = isolated
    ? `/${isDb ? "db" : "excel"}-agent/${encodeURIComponent(workspace.id)}/${encodeURIComponent(provider.id)}`
    : agentBaseUrl(workspace.id, provider.id, dev);
  const { resolvedTheme } = usePreferences();
  const isCodex = provider.kind === "codex";
  const workspaceClaude = !isolated && provider.kind === "claude";
  // Plan is an explicit choice for this conversation, never a saved provider default.
  const [localPlan, setLocalPlan] = useState(false);
  const claudePlan = claudePlanChoice?.enabled ?? localPlan;
  const claudeMode = claudePlan ? "plan" : "bypassPermissions";
  const planHost = isCodex || isDb ? null : workspacePlanHost;
  const [preview, setPreview] = useState<PlanViewState | null>(null);
  const [child, setChild] = useState<{
    id: string;
    label: string;
    parentId: string | null;
    running: boolean;
  } | null>(null);
  const transcriptFetch = useAgentFetch(isolated ? undefined : workspace.project_id);
  const transcriptClient = useMemo(() => child && createHttpAgentClient({
    baseUrl, fetch: transcriptFetch,
    getHeaders: () => ({ "X-Studio-Parent-Session": child.parentId ?? "" }),
  }), [baseUrl, child, transcriptFetch]);
  const [allowLocalDelegation, setAllowLocalDelegation] = useState(false);
  const [localTeam, setLocalTeam] = useState(false);
  const [targetGroup, setTargetGroup] = useState<TargetGroup | null>(null);
  const [composerReady, setComposerReady] = useState(false);
  const [lastFinishedRun, setLastFinishedRun] = useState<string | null>(null);
  const planViewRef = useRef<HTMLElement>(null);

  const renderSubagents = useCallback((agents: readonly Subagent[]) => (
    <SubagentProgress
      key={sessionId}
      agents={agents}
      onOpenTranscript={(id, label, running) => setChild({ id, label, running, parentId: sessionId ?? null })}
    />
  ), [sessionId]);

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

  const completions = useAgentCompletions();
  const studio = isDb ? "db" : isExcel ? "excel" : dev ? "dev" : "ssd";
  useLayoutEffect(() => {
    if (!isolated || !completions) return;
    completions.openers.set(studio, target => target.projectId === workspace.project_id &&
      target.workspaceId === workspace.id && target.session === sessionId);
    return () => { completions.openers.delete(studio); };
  }, [isolated, completions, studio, workspace.project_id, workspace.id, sessionId]);

  const { client, currentRun, excelApproval, onSend, onRecovered, onRunStateChange, checkingRun } = useAgentChatClient({
    baseUrl, isolated, isDb, isCodex, projectId: workspace.project_id, providerId: provider.id, runtimeBusy, onSessionListStart,
    onActivity(status, title, session) {
      onActivity?.(status, title);
      if (status === "completed" && session) {
        completions?.add({ studio, projectId: workspace.project_id, workspaceId: workspace.id,
          providerId: provider.id, provider: provider.label, session, title: title ?? "대화 열기" });
      }
    },
  });
  useLayoutEffect(() => {
    if (!panelKey) return;
    if (checkingRun !== undefined) onRunRecoveryChange?.(panelKey, checkingRun);
    return () => onRunRecoveryChange?.(panelKey, false);
  }, [panelKey, checkingRun, onRunRecoveryChange]);
  const notify = useNotify();
  const storageKey = runOptionsStorageKey(dev ? `dev.${provider.id}` : isolated ? `${isDb ? "db" : "excel"}.${provider.id}` : provider.id);
  const runtime = useAgentRuntime({ client, storageKey, provider, active, runtimeBusy, isolated });
  const { setOptions } = runtime;

  // Keep the selection when the first message creates this conversation.
  const previousSession = useRef(sessionId);
  useLayoutEffect(() => {
    if (previousSession.current && previousSession.current !== sessionId) {
      setTargetGroup(null);
      setLocalPlan(false);
    }
    previousSession.current = sessionId;
  }, [sessionId]);
  useLayoutEffect(() => {
    setTargetGroup(null);
    setLocalPlan(false);
  }, [workspace.id]);

  // Background conversations can send queued messages for a different workspace.
  const selectionTargets = usePcTargets(workspace.id);
  const pcTargets = dev || isolated ? null : selectionTargets.pcTargets;
  const pcBlocked = pcTargets !== null && (!pcTargets.length || selectionTargets.stale);
  const subagents = useSubagentLimit(dev, sessionId, draftLimit, onDraftLimitChange);
  const model = useMemo(
    () => runtime.catalog?.models.find((item) => item.id === runtime.options.model),
    [runtime.catalog, runtime.options.model],
  );
  const showLimit = autoDelegate && !isolated && !pcTargets && !targetGroup &&
    (isCodex || workspaceClaude || (provider.kind === "local" && model?.supports_goal !== false));
  const localTools = provider.kind === "local" && model?.supports_goal === true;
  const showLocalTeam = showLimit && localTools;
  const isTeamEnabled = useCallback((content: string) =>
    provider.kind === "local" ? showLocalTeam && localTeam : showLimit && isTeamRequest(content),
  [provider.kind, showLimit, showLocalTeam, localTeam]);
  const showLocalDelegation = !isolated && !pcTargets && !targetGroup && isCodex && localDelegationAvailable;
  const getClientContext = useCallback((content: string): ClientContext => {
    if (db) return {
      db_source_id: db.sourceId,
      ...(db.markdown.length > 0 && { db_markdown: [...db.markdown] }),
    };
    if (excel) return {
      excel_book_id: excel.bookId,
      ...(excel.shareValues && { excel_share_values: true }),
      excel_scope_id: excel.scopeId,
      ...(excel.sourceId && { excel_source_id: excel.sourceId }),
    };
    if (pcBlocked) throw new Error("대상 PC를 다시 선택하거나 PC 선택을 종료하세요.");
    if (!pcTargets && targetGroup) requireSavedGroup(workspace.id, targetGroup);
    const group = pcTargets ? { name: "선택한 PC", environments: pcTargets, consoles: [] } : targetGroup;
    setAllowLocalDelegation(false);
    setLocalTeam(false);
    return {
      active_workspace_id: workspace.id,
      ...(showLimit && { max_subagents: subagents.value }),
      ...(isTeamEnabled(content) && { agent_team: true }),
      active_terminal_id: group ? null : activeTerminal?.id ?? null,
      ...(group && { target_group: group }),
      ...(showLocalDelegation && allowLocalDelegation && { allow_local_delegation: true }),
    };
  }, [db, excel, pcBlocked, pcTargets, showLimit, isTeamEnabled, subagents.value, showLocalDelegation, allowLocalDelegation, targetGroup, workspace.id, activeTerminal?.id]);
  useEffect(() => {
    setAllowLocalDelegation(false);
  }, [showLocalDelegation, sessionId]);
  useEffect(() => {
    setLocalTeam(false);
  }, [showLocalTeam, provider.id, sessionId]);

  // Terminal and artifact lists already follow the events socket (`terminals_changed`, ...).
  // Git state has no event, and a shell command or `terminal_run` may have switched the branch or
  // added a worktree, so the project's workspaces are re-read after such tool calls.
  const { reloadWorkspaces, workspaces } = useProjects();
  const projectId = workspace.project_id;
  const listing = workspaces[projectId];
  const api = useApi();
  const additions = useRef(new Set<string>());
  const knownAtSend = useRef<Set<string> | null>(null);
  const latestRun = useRef("");
  const [created, setCreated] = useState<{ target: Workspace; session: string; run: string } | null>(null);
  const [discovering, setDiscovering] = useState(0);
  const waitingForTarget = discovering > 0 || !!created;
  useLayoutEffect(() => {
    if (!panelKey || !waitingForTarget) return;
    onDiscoveryChange?.(panelKey, true);
    return () => onDiscoveryChange?.(panelKey, false);
  }, [panelKey, waitingForTarget, onDiscoveryChange]);
  const verifyCheckout = useCallback((session: string, run: string, known: Set<string>) => {
    setDiscovering((count) => count + 1);
    void api.worktreeTarget({
      dev, project_id: projectId, workspace_id: workspace.id, provider_id: provider.id,
      session_id: session, run_id: run,
    }).then(({ target_id, branch, fresh }) => {
      if (!target_id || (!fresh && known.has(target_id)) || latestRun.current !== run) {
        void reloadWorkspaces(projectId, "discovery");
        return;
      }
      return reloadWorkspaces(projectId, { discover: target_id }).then((entries) => {
        const target = entries.find((entry) => entry.id === target_id && entry.branch === branch);
        if (latestRun.current === run && target) {
          setCreated({ target, session, run });
        } else if (!target && entries.length) {
          void reloadWorkspaces(projectId, "background");
        }
      });
    }, () => { void reloadWorkspaces(projectId, "discovery"); })
      .catch(() => { /* Keep the source panel. */ })
      .finally(() => setDiscovering((count) => count - 1));
  }, [api, dev, projectId, provider.id, reloadWorkspaces, workspace.id]);
  useLayoutEffect(() => {
    onSend.current = () => {
      latestRun.current = "";
      additions.current.clear();
      setCreated(null);
      knownAtSend.current = onWorktree && !pcTargets && !targetGroup && listing?.data
        ? new Set(listing.data.map((item) => item.id)) : null;
    };
    onRecovered.current = (session, run) => {
      if (!knownAtSend.current) return;
      latestRun.current = run;
      verifyCheckout(session, run, knownAtSend.current);
    };
    return () => { onRecovered.current = null; onSend.current = null; };
  }, [onSend, onRecovered, onWorktree, pcTargets, targetGroup, listing, verifyCheckout]);
  useEffect(() => {
    if (!created) return;
    setCreated(null);
    if (matchesCheckout(created.target, listing?.data) && latestRun.current === created.run) {
      onWorktree?.(created.target, created.session, created.run);
    }
  }, [created, listing, onWorktree]);
  const draft = useReviewDraft(workspace, provider, sessionId, !isolated && active && !child && !preview, panelKey, onDraftChange, dev);
  const { setReady: setDraftReady } = draft;
  const handleComposerReady = useCallback((ready: boolean) => {
    setDraftReady(ready);
    setComposerReady(ready);
  }, [setDraftReady]);
  const { setOutstanding } = selectionTargets;
  const handleImageDraftChange = useCallback((attached: boolean) => {
    if (panelKey) onImageDraftChange?.(panelKey, attached);
  }, [panelKey, onImageDraftChange]);
  const handleSteeringOutstandingChange = useCallback((outstanding: boolean) => {
    if (!dev && !isolated) setOutstanding(outstanding);
    if (panelKey) onSteeringOutstandingChange?.(panelKey, outstanding);
  }, [dev, isolated, setOutstanding, panelKey, onSteeringOutstandingChange]);
  const { onToolCompleted, actionFor, cards, dialog: artifactDialog } = useArtifactProposal(projectId, sessionId);
  function changeOptions(patch: Partial<RunOptions>) {
    if (workspaceClaude && patch.permission_mode) {
      const setPlan = claudePlanChoice?.onChange ?? setLocalPlan;
      setPlan(patch.permission_mode === "plan");
      if (currentRun.current) notify.info("선택한 권한 모드는 다음 요청부터 적용됩니다.");
      return;
    }
    setOptions(patch);
  }
  const reloadTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (!reloadTimer.current) return;
      clearTimeout(reloadTimer.current);
      reloadTimer.current = null;
      reloadWorkspaces(projectId, "background");
    },
    [reloadWorkspaces, projectId],
  );
  const handleEvent = useCallback(
    (event: AgentEvent) => {
      switch (event.type) {
        case "run_started":
          if (latestRun.current !== event.run_id) {
            latestRun.current = event.run_id;
            additions.current.clear();
            setCreated(null);
          }
          if (isolated && (currentRun.current?.session !== event.session_id ||
            (currentRun.current.id && currentRun.current.id !== event.run_id))) return;
          if (currentRun.current?.session !== event.session_id) {
            currentRun.current = {
              session: event.session_id, id: event.run_id,
            };
          } else {
            currentRun.current.id = event.run_id;
            if (isolated) currentRun.current.handledCalls ??= new Set();
          }
          return;
        case "run_completed":
        case "run_failed":
        case "run_cancelled":
          currentRun.current = null;
          setLastFinishedRun(event.run_id);
          setChild((current) => current?.running ? { ...current, running: false } : current);
          return;
        case "subagent_updated":
          if (!isSubagentActive(event.subagent)) {
            setChild((current) => current?.running && current.id === event.subagent.id
              ? { ...current, running: false }
              : current);
          }
          return;
        case "tool_call_started": {
          const run = currentRun.current;
          if (!knownAtSend.current || !run?.sentHere || run.id !== event.run_id) return;
          if (worktreeCommand(event.tool_name, event.arguments)) {
            latestRun.current = event.run_id;
            additions.current.add(event.call_id);
          }
          return;
        }
        case "tool_call_completed":
          if (isolated) {
            const run = currentRun.current;
            if (run?.id !== event.run_id || !run.handledCalls || run.handledCalls.has(event.call_id)) return;
            run.handledCalls.add(event.call_id);
            if (db) {
              dbToolResult(event, db);
            } else if (excel) {
              const result = excelToolResult(event);
              if (result) excel.onResult(result, event.run_id);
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
          if (additions.current.delete(event.call_id) && knownAtSend.current) {
            const known = knownAtSend.current;
            const run = currentRun.current;
            const status = event.content.split(/\r?\n/, 2);
            const failed = status.some((line) => /^(?:Exit code: (?!0\b)|Timed out after |Interrupted:)/i.test(line));
            if (run?.sentHere && run.id === event.run_id && !event.is_error && !failed) {
              verifyCheckout(run.session, event.run_id, known);
              return;
            }
          }
          if (READ_ONLY_TOOL.test(event.tool_name)) return;
          if (reloadTimer.current) clearTimeout(reloadTimer.current);
          reloadTimer.current = setTimeout(() => {
            reloadTimer.current = null;
            reloadWorkspaces(projectId, "background");
          }, WORKSPACE_RELOAD_DELAY_MS);
          return;
        default:
          return;
      }
    },
    [db, excel, dev, active, onPreview, isolated, reloadWorkspaces, projectId, onToolCompleted,
      verifyCheckout],
  );

  // "고정" buttons on agent command calls (architecture.md §9.4).
  const pin = usePinCommand(projectId);
  const getToolCallActions = useCallback((call: ToolCallActionTarget) => {
    if (call.toolName === "delegate_task") {
      const result = readDelegation(call.result);
      if (result) return [{
        id: "open-delegation",
        label: `자식 실행 기록 · ${result.label}`,
        onSelect: () => setChild({ ...result, parentId: call.sessionId, running: false }),
      }];
    }
    return actionFor(call) ?? pin.getToolCallActions(call);
  }, [actionFor, pin.getToolCallActions]);

  useEffect(() => {
    if (!active || (child && child.parentId !== sessionId)) setChild(null);
  }, [active, child, sessionId]);

  // Plan approval switches the run's permission mode; the next turn starts in that mode too.
  const handlePermissionModeChange = useCallback(
    (mode: string) => {
      if (!isCodex && !workspaceClaude) setOptions({ permission_mode: mode });
    },
    [isCodex, workspaceClaude, setOptions],
  );

  const goalMode = isolated ? undefined
    : provider.kind === "local" ? (localTools ? "local" : false)
    : isCodex || (workspaceClaude && !pcTargets && !targetGroup) ? "native" : undefined;
  const localModeControls = goalMode === "local" && (
    <>
      <GoalDraftToggle />
      {showLocalTeam && (
        <div className="alc-runtime-toggle">
          <div className="alc-runtime-toggle-text">
            <span className="alc-runtime-toggle-title">팀 모드</span>
            <span className="alc-runtime-option-detail">다음 요청에서 팀 위임 도구를 사용합니다.</span>
          </div>
          <button type="button" role="switch" aria-label="팀 모드" aria-checked={localTeam}
            className="alc-runtime-switch" disabled={!composerReady}
            onClick={() => setLocalTeam((enabled) => !enabled)}>
            <span className="alc-runtime-switch-thumb" aria-hidden="true" />
          </button>
        </div>
      )}
    </>
  );
  const composerActions = useRuntimeActions(
    {
      ...runtime,
      options: workspaceClaude ? { ...runtime.options, permission_mode: claudeMode } : runtime.options,
      setOptions: changeOptions,
    },
    providerSwitch
      ? { providers: providerSwitch, open: pickerOpen, focus: pickerFocus, onOpenChange: onPickerOpenChange }
      : null,
    goalMode === "local" ? <>{localModeControls}{showLimit && subagents.control}</>
      : showLimit ? subagents.control : undefined,
  );
  const resolveImageUrl = useCallback((path: string) => workspaceImageUrl(workspace, path), [workspace]);

  return (
    <div className="ss-chat-host" data-workspace-id={workspace.id}
      data-conversation={JSON.stringify([workspace.id, provider.id, sessionId])}>
      <ChatPanel
        client={client}
        goalMode={goalMode}
        reconnect={isCodex}
        requestPopups
        showTodos={false}
        queueMessages={!pcBlocked && !transferring}
        queueBlocked={db ? !db.canSend() : !!excel?.updating || !!excel?.historyBlocked || pcBlocked || transferring}
        steering={isDb || pcBlocked || transferring ? undefined : runtime.steering}
        canSteerMessage={(text) => !isTeamEnabled(text)}
        onSteeringOutstandingChange={handleSteeringOutstandingChange}
        renderUserMarkdown
        allowImagePaste
        onImageDraftChange={handleImageDraftChange}
        resolveImageUrl={isolated ? undefined : resolveImageUrl}
        composerDraft={isolated ? isolatedDraft : draft.composerDraft}
        onComposerReadyChange={handleComposerReady}
        onRunStateChange={onRunStateChange}
        sessionId={sessionId}
        onSessionChange={onSessionChange}
        onNewConversation={onNewConversation}
        onOpenConversation={onOpenConversation}
        onConversationDeleted={onConversationDeleted}
        onEvent={handleEvent}
        title={`${provider.label} 에이전트`}
        titleIcon={provider.kind === "claude" || provider.kind === "codex" ? <ProviderIcon kind={provider.kind} /> : undefined}
        placeholder={db ? "SQL·데이터 분석 요청" : excel ? "시트 작업 요청" :
          "작업 요청 · / 명령 · Shift+Enter 줄바꿈"}
        theme={resolvedTheme}
        className="ss-chat"
        contextWindow={model?.context_window ?? undefined}
        modelId={runtime.options.model ?? (runtime.status === "unsupported" ? null : runtime.selection.model)}
        getRunOptions={isolated || isCodex ? () => {
          excelApproval.current = null;
          if (excel?.updating) throw new Error("Excel 작업이 끝난 뒤 다시 시도하세요.");
          if (db && !db.canSend()) throw new Error("SQL 검토 또는 실행이 끝난 뒤 다시 시도하세요.");
          const options = { ...(runtime.requestOptions() ?? runtime.options), permission_mode: null };
          if (isCodex || provider.kind === "claude") {
            const selected = options.model ?? runtime.options.model;
            if (runtime.status !== "ready" ||
              !runtime.catalog?.models.some((item) => item.id === selected && item.available !== false)) {
              throw new Error(`${provider.label}에서 사용할 모델을 확인한 뒤 다시 시도하세요.`);
            }
            options.model = selected;
          }
          excel?.checkHistory?.();
          if (excel?.permission === "auto" && supportsExcelAutoApproval(provider.kind)) {
            excelApproval.current = { bookId: excel.bookId, sessionId, approve: excel.onAutoApprove };
          }
          return options;
        } : workspaceClaude
          ? () => ({ ...(runtime.requestOptions() ?? runtime.options), permission_mode: claudeMode })
          : runtime.requestOptions}
        getClientContext={getClientContext}
        composerStatus={active && provider.available && (isCodex ||
          (provider.kind === "claude" && runtime.options.auth === "subscription" &&
            runtime.catalog?.auth_methods.some(({ id, available }) => id === "subscription" && available !== false))) && (
          <SubscriptionUsageStatus key={baseUrl} client={client} lastFinishedRun={lastFinishedRun} />
        )}
        composerToolbar={
          <>
            {active && provider.kind === "claude" && provider.available && <GatewayBudgetStatus />}
            {pcTargets && <span className="ss-target-groups">
              <ChatChip icon={<Monitor size={14} aria-hidden />} className={pcBlocked ? "alc-chip--warning" : undefined}
                title={pcBlocked ? "대상 PC를 다시 선택하거나 PC 선택을 종료하세요." :
                  `다음 요청 대상 · ${pcTargets.map(({ id }) => id).join(", ")}`}>
                선택한 PC {pcTargets.length}대{pcBlocked && " · 재선택 필요"}
              </ChatChip>
              <IconButton size="sm" label="PC 선택 종료" disabled={selectionTargets.locked} icon={<X size={13} />}
                onClick={() => selectionTargets.setPcTargets(null)} />
            </span>}
            {!isolated && !dev && !pcTargets && <TargetGroups key={workspace.id} workspaceId={workspace.id} selected={targetGroup}
              onChange={setTargetGroup} disabled={!composerReady} />}
            {!isolated && !pcTargets && !targetGroup && activeTerminal && (
              <ChatChip
                icon={<SquareTerminal size={14} aria-hidden />}
                title={`에이전트는 지금 보고 있는 터미널(${activeTerminal.title})을 함께 전달받습니다`}
              >
                {activeTerminal.title}
              </ChatChip>
            )}
            {showLocalTeam && localTeam && <ChatChip title="팀 모드 끄기" aria-label="팀 모드 끄기"
              disabled={!composerReady} onClick={() => setLocalTeam(false)}>팀 모드</ChatChip>}
            {!isolated && showLocalDelegation && (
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
        composerActions={composerActions}
        getToolCallActions={isolated ? undefined : getToolCallActions}
        reloadHistoryOnCancel={provider.kind === "local" || provider.kind === "claude" || isCodex}
        onOpenPlan={planHost ? openPlan : undefined}
        onPlanRequestChange={planHost ? handlePlanRequestChange : undefined}
        onPermissionModeChange={handlePermissionModeChange}
        renderSubagents={renderSubagents}
        groupSubagentsByTurn={!isolated && !pcTargets && !targetGroup}
      />
      {cards}
      {pin.dialog}
      {active && artifactDialog}
      {active && child && transcriptClient && child.parentId === sessionId && (
        <Dialog
          title={`자식 실행 기록 · ${child.label}`}
          size="lg"
          className="ss-agent-delegation"
          onClose={() => setChild(null)}
        >
          <ChatPanel
            key={`${child.id}:${child.running}`}
            client={transcriptClient}
            sessionId={child.id}
            resolveImageUrl={resolveImageUrl}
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
    </div>
  );
}
