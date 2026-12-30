import type {
  RuntimePickerFocus,
  RuntimeProviderGroup,
  RuntimeProviderSource,
  RuntimeProviderSwitch,
  SessionSummary,
} from "@agent-loom/chat-ui";
import { Bot, ChevronDown, GitBranchPlus, ListChecks, Settings } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiError, type AgentProvider, type AgentProviderCatalog, type Project, type Workspace } from "../../api";
import { API_ERROR_CODES } from "../../api/http";
import {
  combineAgentActivity,
  isBusy,
  useAgentActivity,
  useRegisterAgentOpener,
  useReportAgentActivity,
  type AgentActivity,
  type AgentActivitySnapshot,
  type AgentPanelActivity,
} from "../../state/agentActivity";
import { useAgentProviders } from "../../state/catalog";
import { isWorkspaceGone, useProjects, type CheckoutWatch } from "../../state/projects";
import { useSelection } from "../../state/selection";
import { useApi } from "../../state/StudioContext";
import { parseStringRecord, usePersistentState } from "../../state/storage";
import { useShell } from "../layout/shellContext";
import { basename } from "../paths";
import { workspaceLabel } from "../projects/workspaceLabel";
import { CreateWorktreeDialog } from "../projects/WorktreeDialogs";
import { Button } from "../ui/Button";
import { EmptyState, InlineError } from "../ui/Feedback";
import { MenuButton } from "../ui/Menu";
import { LoadingBlock } from "../ui/Spinner";
import { useNotify } from "../ui/Toasts";
import { AgentChat } from "./AgentChat";
import type { ConversationNavigation } from "./AgentMouseGestures";
import { AgentPanelHeader } from "./AgentPanelHeader";
import type { PlanViewHost } from "./AgentPlanView";
import { ProviderIcon } from "./ProviderIcon";
import { useProviderDraftTransfer } from "./reviewTarget";

/**
 * Chat panels kept mounted, the visible one included. Beyond this the least recently shown idle
 * panel goes first. The visible panel and busy ones (a run in progress or waiting for the user)
 * are never let go, so the count can exceed this while they are busy.
 */
export const MAX_KEPT_PANELS = 4;

interface ConversationHistory {
  version: number;
  // Preserve the server's newest-first order, including untitled conversations.
  titles: ReadonlyMap<string, string | undefined>;
}

function usePanelFlags() {
  const [keys, setKeys] = useState(() => new Set<string>());
  // The composer clears the /clear draft and requests a new conversation in the same event.
  const latest = useRef(keys);
  const report = useCallback((key: string, enabled: boolean) => {
    if (latest.current.has(key) === enabled) return;
    const next = new Set(latest.current);
    if (enabled) next.add(key);
    else next.delete(key);
    latest.current = next;
    setKeys(next);
  }, []);
  return [keys, report, (key: string) => latest.current.has(key)] as const;
}

/** Keep the user's choice when available. Default to Codex, then follow catalog order. */
export function pickProvider(providers: AgentProvider[], remembered: string | undefined): AgentProvider | null {
  const available = providers.filter((provider) => provider.available);
  return available.find((provider) => provider.id === remembered) ??
    available.find((provider) => provider.kind === "codex") ?? available[0] ?? null;
}

/**
 * The provider to keep showing while `providers.yaml` cannot be read (`catalog.error`): the list
 * then lacks that file's providers, which are not removed. Rather than falling back to another
 * provider, the one last shown in the workspace stays: from the list, or as its mounted panel last
 * saw it when missing. `null` (pick as usual) when the list is whole, the remembered provider is
 * usable, or nothing can stay.
 */
export function keptProvider(
  catalog: AgentProviderCatalog,
  panels: readonly { key: string; provider: AgentProvider }[],
  workspaceId: string,
  remembered: string | undefined,
  lastShown: string | undefined,
): AgentProvider | null {
  if (!catalog.error || !lastShown) return null;
  if (catalog.providers.some((provider) => provider.id === remembered && provider.available)) return null;
  const listed = catalog.providers.find((provider) => provider.id === lastShown);
  if (listed) return listed.available ? listed : null;
  return panels.find((panel) => inConversationScope(panel.key, sessionKey(workspaceId, lastShown)))?.provider ?? null;
}

export function sessionKey(workspaceId: string, providerId: string): string {
  return `${workspaceId}/${providerId}`;
}

function inConversationScope(key: string, scope: string): boolean {
  return key === scope || key.startsWith(`${scope}/`);
}

function rememberedConversation(scope: string, selected: Record<string, string>): string {
  const key = selected[scope];
  return key && inConversationScope(key, scope) ? key : scope;
}

function providerIcon(kind: string) {
  return kind === "codex" || kind === "claude" ? <ProviderIcon kind={kind} size={14} /> : undefined;
}

/**
 * Tabs of the model picker's provider switch, by `kind`, in this order. A kind gets a tab only
 * when it has providers (no made-up entries, architecture.md §6), except Local LLM, which always
 * shows so it can point to where Local LLMs are added. Other kinds are left out (Settings lists them).
 */
const PROVIDER_TABS: readonly { kind: string; label: string; always?: boolean }[] = [
  { kind: "codex", label: "Codex" },
  { kind: "claude", label: "Claude" },
  { kind: "local", label: "Local LLM", always: true },
  { kind: "openai", label: "OpenAI 호환" },
];

/** The picker's provider tabs for one workspace: availability, reasons and panel activity. */
export function providerGroups(
  providers: readonly AgentProvider[],
  {
    workspaceId,
    activity,
    preferredByKind,
    onManageLocal,
  }: {
    workspaceId: string;
    activity: AgentActivitySnapshot;
    /** The last provider the user chose per kind; a tab switches to it when it is available. */
    preferredByKind: Record<string, string>;
    onManageLocal: () => void;
  },
): RuntimeProviderGroup[] {
  const workspaceActivity = [...activity.values()].filter((item) => item.workspaceId === workspaceId);
  return PROVIDER_TABS.flatMap(({ kind, label, always }) => {
    const members = providers.filter((provider) => provider.kind === kind);
    if (members.length === 0 && !always) return [];
    const local = kind === "local";
    return [
      {
        id: kind,
        label,
        icon: providerIcon(kind),
        providers: members.map((provider) => {
          const status = combineAgentActivity(workspaceActivity
            .filter((item) => item.provider.id === provider.id).map((item) => item.status));
          return {
            id: provider.id,
            label: provider.label,
            icon: providerIcon(provider.kind),
            available: provider.available,
            detail: provider.available ? null : provider.reason || null,
            activity: status,
          };
        }),
        preferred: preferredByKind[kind] ?? null,
        emptyText: local ? "등록된 Local LLM 없음" : undefined,
        manage: local ? { label: "Local LLM 관리", onSelect: onManageLocal } : null,
      },
    ];
  });
}

/**
 * A provider confirmed gone: missing from a catalog that loaded in full. Not from one that failed to
 * load, nor while `providers.yaml` cannot be read (`error`): the list then holds only what could be
 * recovered (the Local LLMs managed in Settings), not that file's providers.
 */
export function isProviderGone(catalog: AgentProviderCatalog | undefined, providerId: string): boolean {
  return catalog !== undefined && !catalog.error && !catalog.providers.some((provider) => provider.id === providerId);
}

/**
 * The model picker's open state, lifted here so the picker can follow a provider switch.
 */
interface PickerState {
  key: string;
  /**
   * What gets focus when it opens: the selected model (from the chip), or after a switch the control
   * the user switched with: the provider tab, or the provider row in the tab's list.
   */
  focus: RuntimePickerFocus;
}

interface Panel {
  key: string;
  projectId: string;
  /** As last seen; the current listing wins when it has the workspace. */
  workspace: Workspace;
  provider: AgentProvider;
}

interface Follow {
  panel: Panel;
  placeholder: string;
  target: Workspace;
  targetKey: string;
  session: string;
  run: string;
}

function missingDirectory(workspace: Workspace) {
  return workspace.prunable || workspace.checkout_available === false;
}

function matchesCheckout(target: Workspace, list: Workspace[] | undefined, verified = false) {
  const destination = list?.find((entry) => entry.id === target.id);
  if (destination?.kind !== "worktree" || missingDirectory(destination) || destination.branch !== target.branch) return false;
  if (target.checkout_root_id !== destination.checkout_root_id) return false;
  if (verified && destination.checkout_available !== true) return false;
  return target.branch !== null || (!!target.head && destination.head === target.head);
}

// Stalled reads restart at minute 1 and minute 3. Never submit the copy twice.
const CHECKOUT_TIMEOUTS = [60_000, 120_000, 180_000];

function verifyContinuation(target: Workspace, reload: ReturnType<typeof useProjects>["reloadWorkspaces"]) {
  const controller = new AbortController();
  return verifyWithRetries(target, reload, controller).finally(() => controller.abort());
}

async function verifyWithRetries(
  target: Workspace, reload: ReturnType<typeof useProjects>["reloadWorkspaces"], lifetime: AbortController,
) {
  const watch: CheckoutWatch = { target, controller: lifetime };
  for (const [index, timeout] of CHECKOUT_TIMEOUTS.entries()) {
    lifetime.signal.throwIfAborted();
    const controller = new AbortController();
    let timer: number | undefined;
    // A manual refresh may supersede this read, but the caller's deadline still applies.
    const deadline = new Promise<never>((_, reject) => {
      timer = window.setTimeout(() => {
        const error = new ApiError("timeout", "워크트리 확인 시간이 초과되었습니다.", 408);
        reject(error);
        controller.abort(error);
      }, timeout);
    });
    try {
      const entries = await Promise.race([
        reload(target.project_id, { id: target.id, watch, signal: controller.signal }), deadline,
      ]);
      if (!matchesCheckout(target, entries, true)) throw new Error("대상 워크트리가 바뀌었습니다.");
      return;
    } catch (error) {
      // A dropped response body can reject with a native TypeError after headers arrive.
      const retryable = error instanceof TypeError || (error instanceof ApiError &&
        (error.code === API_ERROR_CODES.invalidResponse || error.status === 0 || error.status === 408 || error.status >= 500));
      if (!retryable || index === CHECKOUT_TIMEOUTS.length - 1) throw error;
    } finally {
      window.clearTimeout(timer);
    }
    if (!controller.signal.aborted && !lifetime.signal.aborted) await new Promise<void>((resolve) => {
      const done = () => {
        delete watch.retryNow;
        window.clearTimeout(timer);
        lifetime.signal.removeEventListener("abort", done);
        resolve();
      };
      const timer = window.setTimeout(done, 250);
      watch.retryNow = done;
      lifetime.signal.addEventListener("abort", done, { once: true });
    });
  }
}

/**
 * The panels to keep: without those whose workspace is confirmed gone, and with the least
 * recently shown idle ones let go beyond `MAX_KEPT_PANELS`. Returns `panels` itself when unchanged.
 */
export function prunePanels<T extends { key: string }>(
  panels: T[],
  {
    activeKey,
    isGone,
    isBusy,
    lastShown,
    max = MAX_KEPT_PANELS,
  }: {
    activeKey: string | null;
    isGone: (panel: T) => boolean;
    isBusy: (key: string) => boolean;
    lastShown: (key: string) => number;
    max?: number;
  },
): T[] {
  let next = panels.filter((panel) => panel.key === activeKey || !isGone(panel));
  if (next.length > max) {
    const evictable = next
      .filter((panel) => panel.key !== activeKey && !isBusy(panel.key))
      .sort((a, b) => lastShown(a.key) - lastShown(b.key));
    const evicted = new Set(evictable.slice(0, next.length - max).map((panel) => panel.key));
    next = next.filter((panel) => !evicted.has(panel.key));
  }
  return next.length === panels.length ? panels : next;
}

export function AgentSidebar({ hidden, planHost, dev = false, selected = true, onReveal, onPreview, onClearPreview }: {
  hidden: boolean;
  planHost?: PlanViewHost | null;
  dev?: boolean;
  selected?: boolean;
  onReveal?: () => void;
  onPreview?: (url: string) => void;
  onClearPreview?: () => void;
}) {
  const storage = dev ? "dev-agent" : "agent";
  const { activeWorkspace, activeProject, activeTerminal, dispatch, state: selection } = useSelection(dev);
  const { projects, workspaces, reloadWorkspaces, latestWorkspaces } = useProjects();
  const providers = useAgentProviders();
  const activity = useAgentActivity(dev);
  const reportActivity = useReportAgentActivity(dev);
  const { openSettings } = useShell();
  const titleRef = useRef<HTMLHeadingElement>(null);
  const [providerByWorkspace, setProviderByWorkspace] = usePersistentState(`${storage}.provider`, {}, parseStringRecord);
  // Keep existing panel keys for the first registration, including drafts and restored runs.
  const [owners, setOwners] = usePersistentState(`${storage}.workspaceOwners`, {}, parseStringRecord);
  const panelScope = useCallback((workspace: Workspace) => {
    const owner = owners[workspace.id];
    return owner && owner !== workspace.project_id ? `${workspace.project_id}:${workspace.id}` : workspace.id;
  }, [owners]);
  useLayoutEffect(() => {
    if (selected && activeWorkspace && !owners[activeWorkspace.id]) {
      setOwners((prev) => ({ ...prev, [activeWorkspace.id]: activeWorkspace.project_id }));
    }
  }, [selected, activeWorkspace, owners, setOwners]);
  // The last provider chosen per kind (e.g. which Local LLM), for every workspace.
  const [providerByKind, setProviderByKind] = usePersistentState(`${storage}.providerByKind`, {}, parseStringRecord);
  const [sessions, setSessions] = usePersistentState(`${storage}.sessions`, {}, parseStringRecord);
  const [selectedConversations, setSelectedConversations] = usePersistentState(`${storage}.selectedConversations`, {}, parseStringRecord);
  const [histories, setHistories] = useState<Record<string, ConversationHistory>>({});
  const historyVersion = useRef(0);
  // Keep an explicit plan choice with the conversation even when its idle panel is evicted.
  const [claudePlans, setClaudePlans] = useState(() => new Set<string>());
  const changeClaudePlan = (key: string, enabled: boolean) => {
    setClaudePlans((previous) => {
      if (previous.has(key) === enabled) return previous;
      const next = new Set(previous);
      if (enabled) next.add(key);
      else next.delete(key);
      return next;
    });
  };
  const [draftKeys, reportDraft, hasDraft] = usePanelFlags();
  const [imageKeys, reportImages] = usePanelFlags();
  const [steeringKeys, reportSteering] = usePanelFlags();
  const [recoveringKeys, reportRecovery] = usePanelFlags();
  const transferDraft = useProviderDraftTransfer(dev, sessions);

  // Every visited conversation keeps its chat mounted, hidden while another is shown:
  // unmounting a chat cancels its run and drops its pending approval requests. First-visit order
  // (not recency), so a shown panel is never moved in the DOM.
  const [panels, setPanels] = useState<Panel[]>([]);
  const api = useApi();
  const notify = useNotify();
  const [following, setFollowing] = useState<Record<string, Follow>>({});
  const [pendingSources, setPendingSources] = usePersistentState(`${storage}.pendingSources`, {}, parseStringRecord);
  const transfers = useRef(new Map<Follow, { request: Promise<{ session_id: string }>; activity: AgentPanelActivity }>());
  const [firstOpened, setFirstOpened] = useState<string[]>([]);

  const [creating, setCreating] = useState<{ project: Project; provider: AgentProvider } | null>(null);
  const workspaceId = selected && activeWorkspace ? panelScope(activeWorkspace) : undefined;
  const catalog = providers.data;
  // The provider each workspace last showed (see keptProvider).
  const [shownProvider, setShownProvider] = useState<Record<string, string>>({});
  const remembered = workspaceId ? providerByWorkspace[workspaceId] : undefined;
  // During a worktree transfer the source panel still owns the run and its approvals.
  const livePanelKey = (key: string | null) =>
    Object.values(following).find((item) => item.targetKey === key)?.panel.key ?? key;
  // A removed or unavailable provider can still have an approval or cancel endpoint in use.
  const requested = remembered ?? (workspaceId && shownProvider[workspaceId]);
  const requestedKey = workspaceId && requested
    ? livePanelKey(rememberedConversation(sessionKey(workspaceId, requested), selectedConversations))
    : null;
  const liveProvider =
    requestedKey && (following[requestedKey] || isBusy(activity.get(requestedKey)?.status))
      ? panels.find((panel) => panel.key === requestedKey)?.provider
      : null;
  const provider =
    catalog && workspaceId
      ? (liveProvider ??
        keptProvider(catalog, panels, workspaceId, remembered, shownProvider[workspaceId]) ??
        pickProvider(catalog.providers, remembered))
      : null;
  const selectedKey = workspaceId && provider
    ? rememberedConversation(sessionKey(workspaceId, provider.id), selectedConversations)
    : null;
  // Removing a checkout automatically clears the selection before a pending copy can fail.
  const lastSelection = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (workspaceId) lastSelection.current = selectedKey;
  }, [workspaceId, selectedKey]);
  const panelKey = livePanelKey(selectedKey);
  // A deleted checkout can remain selected after teardown. Never restore a session there.
  const missingCheckout = activeWorkspace && missingDirectory(activeWorkspace) && !panels.some((panel) => panel.key === panelKey);
  const activeKey = missingCheckout ? null : panelKey;
  if (workspaceId && provider && shownProvider[workspaceId] !== provider.id) {
    setShownProvider({ ...shownProvider, [workspaceId]: provider.id });
  }

  // A URL from the previous conversation must not be offered in a different one.
  useLayoutEffect(() => { onClearPreview?.(); }, [activeKey, onClearPreview]);

  // Belongs to one panel: showing any other panel (another workspace, a background run) closes it.
  const [picker, setPicker] = useState<PickerState | null>(null);
  if (picker && picker.key !== activeKey) setPicker(null);

  // A followed key may only reveal an existing source panel, never mount it at the destination.
  if (activeKey && activeKey === selectedKey && activeWorkspace && provider && !panels.some((panel) => panel.key === activeKey)) {
    if (!firstOpened.includes(activeKey)) setFirstOpened([...firstOpened, activeKey]);
    setPanels([...panels, { key: activeKey, projectId: activeWorkspace.project_id, workspace: activeWorkspace, provider }]);
  }

  const shownAt = useRef(new Map<string, number>());
  const focusAfterSwitch = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (!hidden && activeKey && focusAfterSwitch.current === activeKey) {
      focusAfterSwitch.current = null;
      titleRef.current?.focus({ preventScroll: true });
    }
  }, [activeKey, hidden]);
  useEffect(() => {
    if (activeKey) shownAt.current.set(activeKey, performance.now());
  }, [activeKey]);

  // Keep the order of restorable drafts even after their panels leave the cache.
  useEffect(() => {
    const retained = new Set([...panels.map(({ key }) => key), ...activity.keys(), ...draftKeys, ...imageKeys]);
    setFirstOpened((previous) => {
      const next = previous.filter((key) => retained.has(key));
      return next.length === previous.length ? previous : next;
    });
  }, [panels, activity, draftKeys, imageKeys]);

  const keepPanel = useCallback((key: string) =>
    !!following[key] || isBusy(activity.get(key)?.status) || recoveringKeys.has(key) || steeringKeys.has(key) || imageKeys.has(key),
  [activity, following, recoveringKeys, steeringKeys, imageKeys]);

  // Git may still list a deleted checkout until its worktree metadata is pruned.
  const sourceMissing = useCallback(({ panel }: Follow) => {
    const list = workspaces[panel.projectId];
    return isWorkspaceGone(projects, workspaces, panel.projectId, panel.workspace.id) ||
      (list?.status === "ready" && list.data?.some((entry) => entry.id === panel.workspace.id && missingDirectory(entry)));
  }, [projects, workspaces]);

  // A panel goes only when its workspace is really gone (worktree removed, project unregistered)
  // or, once idle, its provider (e.g. a Local LLM deleted in Settings); never because a list
  // failed to load (or `providers.yaml` could not be read), or to make room while it is busy.
  useEffect(() => {
    const busy = (key: string) => isBusy(activity.get(key)?.status);
    const gone = (key: string, projectId: string, workspaceId: string, providerId: string) =>
      (following[key] ? sourceMissing(following[key]) : isWorkspaceGone(projects, workspaces, projectId, workspaceId)) ||
      (isProviderGone(catalog, providerId) && !busy(key) && !following[key]);
    for (const [key, item] of activity) {
      if (gone(key, item.projectId, item.workspaceId, item.provider.id)) reportActivity(key, null);
    }
    const activeTransfer = activeKey && following[activeKey];
    setPanels((previous) =>
      prunePanels(previous, {
        activeKey: activeTransfer && sourceMissing(activeTransfer) ? null : activeKey,
        isGone: (panel) => gone(panel.key, panel.projectId, panel.workspace.id, panel.provider.id),
        isBusy: keepPanel,
        lastShown: (key) => shownAt.current.get(key) ?? 0,
      }),
    );
  }, [activeKey, activity, projects, workspaces, catalog, reportActivity, keepPanel, following, sourceMissing]);

  const changeSession = (key: string, sessionId: string | null) => {
    if (sessionId) {
      setSessions((previous) => ({ ...previous, [key]: sessionId }));
      return;
    }
    if (key === activeKey) onClearPreview?.();
    reportActivity(key, null);
    reportDraft(key, false);
    reportImages(key, false);
    changeClaudePlan(key, false);
    setSessions((previous) => {
      if (!(key in previous)) return previous;
      const next = { ...previous };
      delete next[key];
      return next;
    });
  };

  const currentWorkspace = (panel: Panel): Workspace =>
    panel.key === activeKey && activeWorkspace?.id === panel.workspace.id && activeWorkspace.project_id === panel.projectId
      ? activeWorkspace
      : (workspaces[panel.projectId]?.data?.find((workspace) => workspace.id === panel.workspace.id) ?? panel.workspace);
  const currentProvider = (panel: Panel): AgentProvider =>
    catalog?.providers.find((item) => item.id === panel.provider.id) ?? panel.provider;

  const showPanel = useCallback(
    (workspace: Workspace, chosen: AgentProvider, key?: string) => {
      setPicker(null);
      dispatch({ type: "expandProject", projectId: workspace.project_id });
      dispatch({ type: "selectWorkspace", projectId: workspace.project_id, workspaceId: workspace.id });
      const scope = panelScope(workspace);
      setProviderByWorkspace((previous) => ({ ...previous, [scope]: chosen.id }));
      setProviderByKind((previous) => ({ ...previous, [chosen.kind]: chosen.id }));
      if (key) {
        setSelectedConversations((previous) => ({ ...previous, [sessionKey(scope, chosen.id)]: key }));
      }
    },
    [dispatch, panelScope, setProviderByWorkspace, setProviderByKind, setSelectedConversations],
  );

  const conversationInScope = (scope: string, id: string) =>
    Object.keys(sessions).find((key) => inConversationScope(key, scope) && sessions[key] === id);

  // After a reload only the originating mount can resume the run and its approvals.
  useEffect(() => {
    if (!selectedKey || !provider || !activeWorkspace || missingDirectory(activeWorkspace) || sessions[selectedKey]) return;
    const source = pendingSources[selectedKey];
    if (!source || following[source] || !sessions[source]) return;
    const original = workspaces[activeWorkspace.project_id]?.data?.find((entry) =>
      inConversationScope(source, sessionKey(panelScope(entry), provider.id)));
    if (!original || missingDirectory(original)) return;
    showPanel(original, provider, source);
    setPendingSources((previous) => Object.fromEntries(Object.entries(previous).filter(([, key]) => key !== source)));
  }, [selectedKey, provider, activeWorkspace, sessions, pendingSources, following, workspaces, showPanel, setPendingSources]);

  const follow = (panel: Panel, target: Workspace, session: string, run: string) => {
    const { key, provider } = panel;
    const current = activity.get(key);
    if (following[key] || hasDraft(key) || imageKeys.has(key) || steeringKeys.has(key) ||
        !current || sessions[key] !== session || target.id === panel.workspace.id ||
        current.status === "cancelled" || current.status === "failed") return;
    const targetId = panelScope(target);
    if (!owners[target.id]) setOwners((prev) => ({ ...prev, [target.id]: target.project_id }));
    const targetScope = sessionKey(targetId, provider.id);
    const targetKey = `${targetScope}/${crypto.randomUUID()}`;
    // A pending approval can arrive in the same render as the worktree change.
    reportActivity(key, (latest) => ({ ...latest, workspaceId: target.id }));
    const scope = sessionKey(panelScope(panel.workspace), provider.id);
    const fresh = `${scope}/${crypto.randomUUID()}`;
    setPendingSources((previous) => ({ ...previous, [fresh]: key, [targetKey]: key }));
    setFollowing((previous) => ({ ...previous, [key]: { panel, target, targetKey, session, run, placeholder: fresh } }));
    setSelectedConversations((previous) => ({
      ...previous,
      ...(rememberedConversation(scope, previous) === key && { [scope]: fresh }),
      ...(!previous[targetScope] && workspaceId !== targetId && { [targetScope]: targetKey }),
    }));
    if (workspaceId !== targetId) {
      setProviderByWorkspace((previous) => previous[targetId] ? previous : { ...previous, [targetId]: provider.id });
    }
    if (activeKey === key) showPanel(target, provider, targetKey);
  };

  // A transfer can finish after a manual switch. Only the original selection follows it.
  useEffect(() => {
    let stale = false;
    for (const item of Object.values(following)) {
      const { panel, target, targetKey, session, run } = item;
      const { key, provider, workspace } = panel;
      // A submitted copy can succeed even after the source panel and its activity are gone.
      let transfer = transfers.current.get(item);
      const current = activity.get(key) ?? transfer?.activity;
      const sourceGone = sourceMissing(item);
      const finish = (id?: string) => {
        if (stale) return;
        if (id && !matchesCheckout(target, latestWorkspaces(panel.projectId))) {
          notify.error("워크트리로 대화를 옮기지 못했습니다", new Error("대상 워크트리가 바뀌었습니다."));
          id = undefined;
        }
        transfers.current.delete(item);
        setPendingSources((previous) => {
          const next = { ...previous };
          delete next[targetKey];
          delete next[item.placeholder];
          return next;
        });
        setFollowing((previous) => {
          const next = { ...previous };
          delete next[key];
          return next;
        });
        if (!id || !current) {
          if (sourceGone) return;
          reportActivity(key, (latest) => ({ ...latest, workspaceId: workspace.id }));
          const scope = sessionKey(panelScope(workspace), provider.id);
          if (sessions[key] === session && !sessions[item.placeholder] && !draftKeys.has(item.placeholder) && !imageKeys.has(item.placeholder)) {
            setSelectedConversations((previous) => previous[scope] === item.placeholder
              ? { ...previous, [scope]: key } : previous);
          }
          const previous = selection.workspaceId ? selection : selection.clearedWorkspace;
          const cleared = !activeWorkspace && lastSelection.current === targetKey &&
            isWorkspaceGone(projects, workspaces, panel.projectId, target.id);
          if (selected && previous?.projectId === panel.projectId && previous.workspaceId === target.id &&
              (selectedKey === targetKey || cleared) && sessions[key] === session) showPanel(workspace, provider, key);
          return;
        }
        const reopened = rememberedConversation(sessionKey(panelScope(workspace), provider.id), selectedConversations) === key;
        setSessions((previous) => {
          const next = { ...previous, [targetKey]: id };
          if (!reopened) delete next[key];
          return next;
        });
        if (!reopened) setPanels((previous) => previous.filter((entry) => entry.key !== key));
        reportActivity(key, null);
        reportActivity(targetKey, { ...current, workspaceId: target.id });
        if (claudePlans.has(key)) changeClaudePlan(targetKey, true);
        if (!reopened) changeClaudePlan(key, false);
        if (selectedKey === targetKey) notify.info(`${workspaceLabel(target)} 워크트리에서 대화를 이어갑니다.`);
      };
      if ((!transfer && (sourceGone || !matchesCheckout(target, workspaces[panel.projectId]?.data))) ||
          !current || sessions[key] !== session || (projects.data && !projects.data.some((p) => p.id === panel.projectId)) ||
          current.status === "cancelled" || current.status === "failed") {
        finish();
        continue;
      }
      if (isBusy(current.status) || recoveringKeys.has(key)) continue;
      if (draftKeys.has(key) || imageKeys.has(key) || steeringKeys.has(key)) {
        notify.info("작성 중인 메시지를 유지하기 위해 원래 대화에 남았습니다.");
        finish();
        continue;
      }
      if (!transfer) {
        const request = api.continueInWorktree({
          dev, project_id: panel.projectId, workspace_id: workspace.id, target_id: target.id,
          session_id: session, provider_id: provider.id, run_id: run, branch: target.branch,
        }).then(async (result) => {
          // A refresh started before the copy may still expose an old branch or detached HEAD.
          await verifyContinuation(target, reloadWorkspaces);
          return result;
        });
        transfer = { request, activity: current };
        transfers.current.set(item, transfer);
      }
      void transfer.request.then(({ session_id }) => finish(session_id), (error: unknown) => {
        if (stale) return;
        notify.error("워크트리로 대화를 옮기지 못했습니다", error);
        finish();
      });
    }
    return () => { stale = true; };
  }, [activity, api, claudePlans, dev, draftKeys, following, imageKeys, notify, projects, reloadWorkspaces, latestWorkspaces, sourceMissing, recoveringKeys, reportActivity,
    activeWorkspace, panelScope, selected, selection, selectedConversations, selectedKey, sessions, setSessions, setSelectedConversations,
    setPendingSources, showPanel, steeringKeys, workspaces]);

  const openConversation = (workspace: Workspace, chosen: AgentProvider, sessionId?: string) => {
    const scope = sessionKey(panelScope(workspace), chosen.id);
    if (!sessionId) {
      // Close idle panels, including sessions remembered from a previous page load.
      // Server history stays available for the history dialog and horizontal gestures.
      const closed = new Set([...Object.keys(sessions), ...activity.keys(), ...panels.map(({ key }) => key)]
        .filter((key) => inConversationScope(key, scope) && !keepPanel(key) && !hasDraft(key)));
      for (const key of closed) {
        reportActivity(key, null);
        shownAt.current.delete(key);
      }
      setPanels((previous) => previous.filter(({ key }) => !closed.has(key)));
      setClaudePlans((previous) => new Set([...previous].filter((key) => !closed.has(key))));
      setSessions((previous) => Object.fromEntries(Object.entries(previous).filter(([key]) => !closed.has(key))));
    }
    const existing = sessionId ? conversationInScope(scope, sessionId) : undefined;
    const key = existing ?? `${scope}/${crypto.randomUUID()}`;
    if (!existing && sessionId) setSessions((previous) => ({ ...previous, [key]: sessionId }));
    focusAfterSwitch.current = key;
    showPanel(workspace, chosen, key);
  };

  const removeConversation = (workspace: Workspace, chosen: AgentProvider, sessionId: string) => {
    const scope = sessionKey(panelScope(workspace), chosen.id);
    const version = ++historyVersion.current;
    setHistories((previous) => {
      const titles = new Map(previous[scope]?.titles);
      titles.delete(sessionId);
      return { ...previous, [scope]: { version, titles } };
    });
    const key = conversationInScope(scope, sessionId);
    if (!key) return;
    if (key === activeKey) onClearPreview?.();
    reportActivity(key, null);
    reportDraft(key, false);
    reportImages(key, false);
    changeClaudePlan(key, false);
    setSessions((previous) => {
      if (previous[key] !== sessionId) return previous;
      const next = { ...previous };
      delete next[key];
      return next;
    });
    if (key === activeKey) return;
    setSelectedConversations((previous) => {
      if (previous[scope] !== key) return previous;
      const next = { ...previous };
      const remaining = Object.keys(sessions).find((other) => other !== key && inConversationScope(other, scope) && sessions[other]);
      if (remaining) next[scope] = remaining;
      else delete next[scope];
      return next;
    });
  };

  const beginHistoryLoad = (scope: string) => {
    // Multiple panels in the same scope can finish loading in a different order.
    const version = ++historyVersion.current;
    return (summaries: readonly SessionSummary[]) => {
      const titles = new Map<string, string | undefined>();
      for (const item of summaries) {
        if (typeof item?.id === "string" && item.id) {
          titles.set(item.id, typeof item.title === "string" && item.title ? item.title : undefined);
        }
      }
      setHistories((previous) => (previous[scope]?.version ?? 0) > version
        ? previous
        : { ...previous, [scope]: { version, titles } });
    };
  };

  const conversationNavigation = (workspace: Workspace, chosen: AgentProvider, key: string): ConversationNavigation => {
    const scope = sessionKey(panelScope(workspace), chosen.id);
    const history = histories[scope]?.titles;
    // An unavailable provider is retained only while the selected panel is busy.
    const available = catalog?.providers.some((entry) => entry.id === chosen.id && entry.available);
    // Drafts and just-started runs can predate their entry in the server's history.
    const local = firstOpened.filter((panelKey) => {
      if (!activity.has(panelKey) && !draftKeys.has(panelKey) && !imageKeys.has(panelKey)) return false;
      const session = sessions[panelKey];
      return inConversationScope(panelKey, scope) && (available || isBusy(activity.get(panelKey)?.status))
        && (!session || !history?.has(session));
    }).reverse();
    const saved = Array.from(history?.keys() ?? []).filter((session) => {
      if (available) return true;
      const panelKey = conversationInScope(scope, session);
      return panelKey && isBusy(activity.get(panelKey)?.status);
    });
    const id = sessions[key];
    const savedIndex = id ? saved.indexOf(id) : -1;
    const index = savedIndex >= 0 ? local.length + savedIndex : local.indexOf(key);
    const action = (position: number) => {
      if (position < 0) return undefined;
      const panelKey = local[position];
      if (panelKey) return () => {
        focusAfterSwitch.current = panelKey;
        showPanel(workspace, chosen, panelKey);
      };
      const target = saved[position - local.length];
      return target ? () => openConversation(workspace, chosen, target) : undefined;
    };
    return { previous: action(index + 1), next: action(index - 1) };
  };

  // The provider is chosen in the model picker's tabs (the panel header has no control for it).
  // Switching shows that provider's own panel, whose picker opens with focus where the user chose
  // it: on the tab, or on the provider row when picked from the tab's list.
  const selectProvider = (workspace: Workspace, providerId: string, source: RuntimeProviderSource) => {
    const chosen = catalog?.providers.find((item) => item.id === providerId);
    if (!chosen?.available || !provider || !activeKey || panelScope(workspace) !== workspaceId) return;
    const scope = sessionKey(workspaceId, providerId);
    let key = rememberedConversation(scope, selectedConversations);
    if (key !== activeKey && draftKeys.has(activeKey)) {
      // Never overwrite a draft or turn it into an instruction for an ongoing run.
      if (draftKeys.has(key) || imageKeys.has(key) || isBusy(activity.get(key)?.status)) {
        key = `${scope}/${crypto.randomUUID()}`;
        setSelectedConversations((previous) => ({ ...previous, [scope]: key }));
      }
      if (transferDraft(workspace, provider, activeKey, chosen, key)) {
        reportDraft(activeKey, false);
        reportDraft(key, true);
      }
    }
    setProviderByWorkspace((previous) => ({ ...previous, [workspaceId]: providerId }));
    setProviderByKind((previous) => ({ ...previous, [chosen.kind]: providerId }));
    setPicker({
      key,
      focus: source === "list" ? "provider-row" : "provider",
    });
  };
  const providerSwitch = (panel: Panel, workspace: Workspace): RuntimeProviderSwitch | undefined =>
    catalog
      ? {
          // A kept panel (see keptProvider) still lists its own provider, so the chip names it.
          groups: providerGroups(withProvider(catalog.providers, panel.provider), {
            workspaceId: workspace.id,
            activity,
            preferredByKind: providerByKind,
            onManageLocal: () => openSettings("providers"),
          }),
          selected: panel.provider.id,
          onSelect: (providerId, source) => selectProvider(workspace, providerId, source),
        }
      : undefined;
  const pickerOpenChange = (key: string) => (open: boolean) =>
    setPicker((previous) => (open ? { key, focus: "model" } : previous?.key === key ? null : previous));

  let placeholder = null;
  if (selected && (!activeWorkspace || !activeProject)) {
    placeholder = <EmptyState compact title="Workspace 미선택" />;
  } else if (selected && missingCheckout) {
    placeholder = <EmptyState compact title={activeWorkspace?.prunable ? "Worktree 폴더가 없습니다" : "워크트리를 사용할 수 없습니다"} />;
  } else if (activeKey && following[activeKey] && !panels.some((panel) => panel.key === activeKey)) {
    placeholder = <LoadingBlock>대화를 옮기는 중…</LoadingBlock>;
  } else if (selected && !provider) {
    placeholder = <AgentProviderStatus providers={providers} />;
  }

  const savedTitle = (key: string) => {
    const id = sessions[key];
    if (!id) return undefined;
    // During transfer the saved history still belongs to the source conversation.
    const scope = key.split("/", 2).join("/");
    return histories[scope]?.titles.get(id) ?? `대화 ${id.slice(0, 8)}`;
  };
  const taskItem = (key: string, workspace: Workspace, chosen: AgentProvider, status?: AgentActivity, title?: string): TaskItem => {
    const project = projects.data?.find((entry) => entry.id === workspace.project_id);
    const branch = workspace.head && !workspace.branch
      ? `${basename(workspace.path)} · ${workspaceLabel(workspace)}` : workspaceLabel(workspace);
    return {
      key,
      status,
      place: project ? `${project.name} · ${branch}` : branch,
      title: title ?? savedTitle(key) ?? "새 대화",
      workspace,
      provider: chosen,
      unavailable: !catalog?.providers.some((entry) => entry.id === chosen.id && entry.available) && !isBusy(status),
      current: key === activeKey,
    };
  };
  const tasks = [...activity].flatMap(([key, item]) => {
    // An idle panel may already have been evicted. Its saved session reopens on selection.
    const panel = panels.find((entry) => entry.key === key);
    const workspace = workspaces[item.projectId]?.data?.find((entry) => entry.id === item.workspaceId) ?? panel?.workspace;
    const chosen = catalog?.providers.find((entry) => entry.id === item.provider.id) ?? panel?.provider;
    return workspace && chosen ? [taskItem(key, workspace, chosen, item.status, item.title)] : [];
  });
  // History and provider metadata can arrive after the first activity on a restored stream.
  useLayoutEffect(() => {
    for (const { key, provider, title, status } of tasks) {
      if (!isBusy(status)) continue;
      const current = activity.get(key);
      if (!current || (current.provider.label === provider.label && current.provider.kind === provider.kind &&
          (current.title || current.fallbackTitle === title))) continue;
      reportActivity(key, (latest) => ({ ...latest, provider, fallbackTitle: latest.title ? undefined : title }));
    }
  }, [activity, tasks, reportActivity]);
  const showTask = (workspace: Workspace, chosen: AgentProvider, key: string) =>
    showPanel(workspace, chosen, following[key]?.targetKey ?? key);
  useRegisterAgentOpener(dev, (key) => {
    const task = tasks.find((item) => item.key === key);
    if (!task || !isBusy(task.status)) return;
    onReveal?.();
    if (hidden || activeKey !== key) focusAfterSwitch.current = key;
    else titleRef.current?.focus({ preventScroll: true });
    showTask(task.workspace, task.provider, key);
  });
  const idleKeys = new Set([...Object.keys(sessions).filter((key) => sessions[key]), ...draftKeys, ...imageKeys]);
  const idleConversations = [...idleKeys].flatMap((key) => {
    const [workspaceId, providerId] = key.split("/");
    if (!activeWorkspace || workspaceId !== panelScope(activeWorkspace) || activity.has(key)) return [];
    const chosen = catalog?.providers.find((entry) => entry.id === providerId);
    return chosen?.available ? [taskItem(key, activeWorkspace, chosen)] : [];
  });
  const canCreate = activeProject?.is_git && activeProject.exists && catalog?.providers.some(
    (entry) => entry.id === provider?.id && entry.available,
  );

  if (!selected && !panels.length) return null;

  return (
    <aside className="ss-agent" aria-label="에이전트" hidden={hidden}>
      {(activeWorkspace || tasks.length > 0) && <AgentPanelHeader kind={provider?.kind} titleRef={titleRef} scopeTitle={activeWorkspace?.path}
        navigation={activeWorkspace && provider && activeKey ? conversationNavigation(activeWorkspace, provider, activeKey) : undefined}
        scope={activeWorkspace ? `${activeProject?.name} · ${workspaceLabel(activeWorkspace)}` : undefined}>
        <AgentTasks
          items={tasks}
          idleConversations={idleConversations}
          onShow={showTask}
          onCreate={canCreate && provider ? () => setCreating({ project: activeProject, provider }) : undefined}
        />
      </AgentPanelHeader>}
      {creating && (
        <CreateWorktreeDialog
          project={creating.project}
          onCreated={(workspace) => showPanel(workspace, creating.provider)}
          onClose={() => setCreating(null)}
        />
      )}
      <div className="ss-agent__body">
        {placeholder}
        {panels.map((panel) => {
          const shown = panel.key === activeKey && placeholder === null;
          const workspace = currentWorkspace(panel);
          return (
            <div key={panel.key} className="ss-agent__panel" hidden={!shown}>
              <AgentChat
                workspace={workspace}
                transferring={!!following[panel.key]}
                onWorktree={(target, session, run) => follow(panel, target, session, run)}
                provider={currentProvider(panel)}
                runtimeBusy={panel.provider.kind === "local" && [...activity.values()].some((run) =>
                  run.workspaceId === workspace.id && run.provider.id === panel.provider.id && isBusy(run.status))}
                active={shown}
                dev={dev}
                onPreview={onPreview}
                panelKey={panel.key}
                claudePlanChoice={{
                  enabled: claudePlans.has(panel.key),
                  onChange: (enabled) => changeClaudePlan(panel.key, enabled),
                }}
                onDraftChange={reportDraft}
                onImageDraftChange={reportImages}
                onSteeringOutstandingChange={reportSteering}
                onRunRecoveryChange={reportRecovery}
                sessionId={sessions[panel.key] || undefined}
                onSessionChange={(id) => changeSession(panel.key, id)}
                onNewConversation={() => openConversation(following[panel.key]?.target ?? workspace, currentProvider(panel))}
                onOpenConversation={(id) => openConversation(workspace, currentProvider(panel), id)}
                onConversationDeleted={(id) => removeConversation(workspace, currentProvider(panel), id)}
                onSessionListStart={() => beginHistoryLoad(sessionKey(panelScope(workspace), panel.provider.id))}
                onActivity={(status, title) => reportActivity(panel.key, {
                  status,
                  title,
                  fallbackTitle: title ? undefined : savedTitle(panel.key),
                  projectId: panel.projectId,
                  workspaceId: following[panel.key]?.target.id ?? workspace.id,
                  provider: currentProvider(panel),
                })}
                activeTerminal={shown && panelScope(workspace) === workspaceId ? activeTerminal : null}
                localDelegationAvailable={catalog?.providers.some((entry) => entry.kind === "local" && entry.available)}
                planHost={planHost}
                agentTitleRef={titleRef}
                providerSwitch={providerSwitch(panel, workspace)}
                pickerOpen={shown && picker?.key === panel.key}
                pickerFocus={picker?.focus}
                onPickerOpenChange={pickerOpenChange(panel.key)}
              />
            </div>
          );
        })}
      </div>
    </aside>
  );
}

/** `providers` with `provider` first when it is missing (as a kept panel last saw it). */
function withProvider(providers: AgentProvider[], provider: AgentProvider): AgentProvider[] {
  return providers.some((item) => item.id === provider.id) ? providers : [provider, ...providers];
}

const TASK_STATES = {
  running: "실행 중",
  awaiting_user: "응답 대기",
  completed: "완료",
  failed: "실패",
  cancelled: "취소",
};

interface TaskItem {
  key: string;
  status?: AgentActivity;
  place: string;
  title: string;
  workspace: Workspace;
  provider: AgentProvider;
  current: boolean;
  unavailable: boolean;
}

function AgentTasks({ items, idleConversations, onShow, onCreate }: {
  items: TaskItem[];
  idleConversations: TaskItem[];
  onShow: (workspace: Workspace, provider: AgentProvider, key: string) => void;
  onCreate?: () => void;
}) {
  if (!items.length && !idleConversations.length && !onCreate) return null;
  const waiting = items.filter((item) => item.status === "awaiting_user").length;
  const running = items.filter((item) => item.status === "running").length;
  const badge = waiting ? `응답 대기 ${waiting}` : running ? `실행 중 ${running}` : null;
  const summary = [
    !items.length && idleConversations.length ? "에이전트 대화" : `에이전트 작업 ${items.length}개`,
    running && `실행 중 ${running}개`,
    waiting && `응답 대기 ${waiting}개`,
  ].filter(Boolean).join(" · ");
  const menuItem = ({ key, status, place, title, workspace, provider, current, unavailable }: TaskItem) => ({
    id: key,
    label: <span title={`${workspace.path}\n${title}`}>{place} · {title}</span>,
    description: [provider.label, status && TASK_STATES[status], unavailable && "Provider 사용 불가"].filter(Boolean).join(" · "),
    icon: <span className="ss-agent-task-icon" data-status={status}><ProviderIcon kind={provider.kind} size={15} /></span>,
    meta: current ? "현재" : undefined,
    disabled: unavailable,
    onSelect: () => onShow(workspace, provider, key),
  });
  return (
    <MenuButton
      label={summary}
      className={`ss-agent__background${waiting > 0 ? " ss-agent__background--approval" : ""}`}
      align="end"
      sections={[
        {
          id: "tasks",
          label: "에이전트 작업",
          items: items.map(menuItem),
        },
        {
          id: "conversations",
          label: "이 Workspace의 대화",
          items: idleConversations.map(menuItem),
        },
        {
          id: "start",
          items: onCreate ? [{
            id: "new-worktree",
            label: "새 Worktree에서 작업…",
            icon: <GitBranchPlus size={15} aria-hidden />,
            onSelect: onCreate,
          }] : [],
        },
      ]}
    >
      {badge ? <span className="ss-agent__background-dot" aria-hidden /> : <ListChecks size={14} aria-hidden />}
      <span aria-hidden>{badge ?? (items.length ? `작업 ${items.length}` : idleConversations.length ? "대화" : "작업")}</span>
      <ChevronDown size={12} aria-hidden />
    </MenuButton>
  );
}

export function AgentProviderStatus({ providers: resource }: { providers: ReturnType<typeof useAgentProviders> }) {
  const { openSettings } = useShell();
  const catalog = resource.data;
  if (!catalog) {
    return resource.status === "loading"
      ? <LoadingBlock>Provider를 확인하는 중…</LoadingBlock>
      : <InlineError title="Provider 목록을 불러오지 못했습니다" error={resource.error} onRetry={resource.reload} />;
  }
  const { providers } = catalog;
  return (
    <EmptyState
      icon={<Bot size={18} aria-hidden />}
      title="사용할 수 있는 Provider가 없습니다"
      description={
        <>
          <p>
            <code className="ss-inline-code ss-agent__config-path">{catalog.config_path}</code>
          </p>
          {catalog.error && <p className="ss-agent__config-error">설정 파일 오류: {catalog.error}</p>}
          {providers.length > 0 && (
            <ul className="ss-agent__reasons">
              {providers.map((provider) => (
                <li key={provider.id}>
                  <strong>{provider.label}</strong>
                  <span>{provider.reason || "사용할 수 없음"}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      }
    >
      <Button size="sm" variant="secondary" icon={<Settings size={13} aria-hidden />} onClick={() => openSettings("providers")}>
        Provider 설정
      </Button>
      <Button size="sm" variant="ghost" onClick={resource.reload}>
        다시 확인
      </Button>
    </EmptyState>
  );
}
