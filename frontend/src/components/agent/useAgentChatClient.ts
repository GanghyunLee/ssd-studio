import { createHttpAgentClient, type AgentClient, type AgentEvent, type RunStatus, type SessionSummary } from "@agent-loom/chat-ui";
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { AgentActivity } from "../../state/agentActivity";
import { useProviderModels } from "../../state/catalog";
import { runtimeKey, usesPreviousMount } from "../../state/providerModels";
import { useStudioDeps } from "../../state/StudioContext";
import { followExcelApproval, type ExcelAutoApproval } from "../excel/excelApproval";

function requestTitle(content: string | null) {
  return content?.trim().split(/\r\n?|\n/, 1)[0]?.trim().slice(0, 100) || undefined;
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

/** A late close after cancellation cannot update a newer run. */
async function* trackStream(
  events: AsyncIterable<AgentEvent>,
  signal: AbortSignal | undefined,
  publish: (status: AgentActivity, interrupted?: boolean) => void,
  resuming = false,
): AsyncGenerator<AgentEvent> {
  let ended = false;
  const finish = (status: "completed" | "failed" | "cancelled") => {
    if (ended) return;
    ended = true;
    publish(status);
  };
  const cancel = () => finish("cancelled");
  if (signal?.aborted) return;
  signal?.addEventListener("abort", cancel);
  // A new connection to an existing run must not overwrite its pending requests.
  if (!resuming) publish("running");
  try {
    for await (const event of events) {
      if (ended) return;
      switch (event.type) {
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
    if (!ended) publish("failed", true);
  }
}

interface ChatClientOptions {
  projectId: string;
  providerId: string;
  runtimeBusy: boolean;
  baseUrl: string;
  isolated: boolean;
  isDb: boolean;
  isCodex: boolean;
  onActivity?: (activity: AgentActivity, title?: string) => void;
  onSessionListStart?: () => (sessions: readonly SessionSummary[]) => void;
}

/** Keep the HTTP client stable through panel updates, including callback changes during a run. */
export function useAgentChatClient({
  baseUrl, isolated, isDb, isCodex, projectId, providerId, runtimeBusy, onActivity, onSessionListStart,
}: ChatClientOptions) {
  const models = useProviderModels(providerId);
  const mountProject = isolated ? undefined : projectId;
  const key = runtimeKey(baseUrl, mountProject);
  const busyRef = useRef(runtimeBusy);
  useLayoutEffect(() => { busyRef.current = runtimeBusy; }, [runtimeBusy]);
  useLayoutEffect(() => runtimeBusy ? models.hold(key) : undefined, [runtimeBusy, models, key]);
  const { fetch: fetchOverride, session } = useStudioDeps();
  const onActivityRef = useRef(onActivity);
  const onSessionListStartRef = useRef(onSessionListStart);
  const runTitle = useRef<string | undefined>(undefined);
  const onRecovered = useRef<((session: string, run: string) => void) | null>(null);
  const onSend = useRef<(() => void) | null>(null);
  const [pendingLookups, setPendingLookups] = useState<number>();
  const settleDrop = useRef<((status: "failed" | "completed" | "cancelled") => void) | null>(null);
  useLayoutEffect(() => {
    onActivityRef.current = onActivity;
  }, [onActivity]);
  // Child layout effects can report a run change while the parent listener is being replaced.
  useLayoutEffect(() => () => { onActivityRef.current = undefined; }, []);
  useLayoutEffect(() => {
    onSessionListStartRef.current = onSessionListStart;
  }, [onSessionListStart]);

  const currentRun = useRef<{
    session: string;
    sentHere?: boolean;
    id?: string;
    handledCalls?: Set<string>;
  } | null>(null);
  // ChatPanel reconciles open requests across replay, gaps and restored runs.
  // Its run error also covers failed restores with no original request signal.
  const onRunStateChange = useCallback((status: RunStatus, waitingForUser: boolean) => {
    if (status === "error") settleDrop.current?.("failed");
    if ((status === "running" || status === "cancelling") && currentRun.current) {
      onActivityRef.current?.(waitingForUser ? "awaiting_user" : "running", runTitle.current);
    }
  }, []);
  const excelApproval = useRef<{
    bookId: string;
    sessionId?: string;
    approve: (approval: ExcelAutoApproval) => void;
  } | null>(null);
  const autoApprovedRuns = useRef(new Set<string>());
  const fetchAgent = useMemo(() => {
    const baseFetch = fetchOverride ?? ((input: RequestInfo | URL, init?: RequestInit) => globalThis.fetch(input, init));
    // A 401/403 from the agent mount comes from the same session check as the REST API
    // (`auth.protect`), so it means the same thing: the browser session is over.
    const fetchWithSession: typeof fetch = async (input, init) => {
      if (!isolated) {
        const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
        headers.set("X-Studio-Project", projectId);
        init = { ...init, headers };
      }
      const response = await baseFetch(input, init);
      if (response.status === 401) session.expire("expired");
      else if (response.status === 403 && (await isForbidden(response))) session.expire("forbidden");
      return response;
    };
    return fetchWithSession;
  }, [fetchOverride, isolated, projectId, session]);
  const client = useMemo<AgentClient>(() => {
    const { compact, ...base } = createHttpAgentClient({
      baseUrl,
      fetch: fetchAgent,
    });
    const reconnect = isCodex && !isolated;
    let requestId: string | undefined;
    const publish = (status: AgentActivity, dropped = false) => {
      if (reconnect && dropped) {
        // Keep the busy status across attempts. A resumed stream supersedes this failure.
        settleDrop.current = (outcome) => publish(outcome);
        return;
      }
      settleDrop.current = null;
      if (status === "completed" || status === "cancelled" || status === "failed") currentRun.current = null;
      onActivityRef.current?.(status, runTitle.current);
    };
    // For new messages and compaction chat-ui aborts the original signal when
    // the entire run settles, even if a subsequent history load fails.
    const watchRun = (id?: string, signal?: AbortSignal) => {
      if (!reconnect) return;
      requestId = id;
      signal?.addEventListener("abort", () => {
        if (requestId === id) settleDrop.current?.("failed");
      }, { once: true });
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
        onSend.current?.();
        watchRun(input.clientRequestId, signal);
        runTitle.current = requestTitle(input.content) ??
          (input.images?.length ? "이미지 " + input.images.length + "장" : undefined);
        currentRun.current = {
          session: id,
          sentHere: true,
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
    client.getRuntime = async (signal) => {
      const shared = await Promise.resolve(models.forRuntime(key)).catch((error: unknown) => {
        // The shared lookup may have raced a YAML save while this workspace kept
        // the previous runtime. Its mounted catalog still owns the active run.
        if (!isCodex && busyRef.current && base.getRuntime) return base.getRuntime(signal);
        throw error;
      });
      const info = "previous_mounts" in shared && usesPreviousMount(shared, baseUrl, mountProject) && base.getRuntime
        ? await base.getRuntime(signal)
        : shared;
      if (isolated && isCodex && "isolated_available" in info && info.isolated_available === false) {
        throw new Error("도구 격리를 지원하는 Codex CLI가 필요합니다.");
      }
      const { catalog } = info;
      if (!catalog || !(isolated || isCodex)) return info;
      return {
        ...info,
        catalog: {
          ...catalog,
          permission_modes: [],
          defaults: {
            ...catalog.defaults,
            permission_mode: null,
          },
        },
      };
    };
    if (!isolated && compact) {
      client.compact = (id, input, signal) => {
        runTitle.current = "대화 요약";
        if (reconnect) currentRun.current = { session: id };
        watchRun(input.clientRequestId, signal);
        return trackStream(compact(id, input, signal), signal, publish);
      };
    }
    // On restore, chat-ui reads history and checks for a live run before resumeRun publishes activity.
    const getActiveRun = base.getActiveRun;
    let restored: { session: string; run: string; title?: string } | undefined;
    if (reconnect && getActiveRun) {
      const lookup = async <T>(request: () => Promise<T>) => {
        setPendingLookups((count) => (count ?? 0) + 1);
        try {
          return await request();
        } finally {
          setPendingLookups((count) => (count ?? 1) - 1);
        }
      };
      client.getSession = (id, signal) => lookup(() => {
        // The same client reads child transcripts. Only the parent's own
        // history reload ends recovery, even if reading that history fails.
        if (currentRun.current?.session === id) settleDrop.current?.("failed");
        return base.getSession(id, signal);
      });
      client.getActiveRun = (id, signal) => lookup(async () => {
        const run = await getActiveRun(id, signal);
        if (!signal?.aborted && run && run.status !== "finished") {
          restored = { session: id, run: run.run_id,
            title: run.kind === "compaction" ? "대화 요약" : requestTitle(run.user_message) };
        }
        const active = currentRun.current;
        const matches = active?.id
          ? active.session === id && run?.run_id === active.id
          : requestId && run?.client_request_id === requestId;
        if (!signal?.aborted && active?.sentHere && active.session === id && matches && run) {
          active.id = run.run_id;
        }
        if (!signal?.aborted && matches && run?.status === "finished") {
          const end = run.terminal?.type;
          // chat-ui reloads history instead of replaying events for finished snapshots.
          if (end === "run_completed" && active?.sentHere && active.session === id) {
            onRecovered.current?.(id, run.run_id);
          }
          settleDrop.current?.(end === "run_completed" ? "completed" : end === "run_cancelled" ? "cancelled" : "failed");
        }
        return run;
      });
      const cancelRun = base.cancelRun;
      if (cancelRun) client.cancelRun = (id, runId, signal) => {
        publish("cancelled");
        return cancelRun(id, runId, signal);
      };
      client.cancel = (id, signal) => {
        publish("cancelled");
        return base.cancel(id, signal);
      };
    }
    const resumeRun = base.resumeRun;
    if (resumeRun) {
      client.resumeRun = (id, runId, input, signal) => {
        if (isolated) currentRun.current = { session: id, id: runId, handledCalls: new Set() };
        else if (isCodex && (currentRun.current?.session !== id || currentRun.current.id !== runId)) {
          runTitle.current = restored?.session === id && restored.run === runId ? restored.title : undefined;
          currentRun.current = { session: id, id: runId };
        }
        settleDrop.current = null;
        return trackStream(resumeRun(id, runId, input, signal), signal, publish, true);
      };
    }
    const listSessions = base.listSessions;
    if (!isolated && listSessions) {
      client.listSessions = async (signal) => {
        const publishList = onSessionListStartRef.current?.();
        const list = await listSessions(signal);
        if (!signal?.aborted && Array.isArray(list?.sessions)) publishList?.(list.sessions);
        return list;
      };
    }
    return client;
  }, [fetchAgent, baseUrl, isolated, isDb, isCodex, models, key, mountProject]);

  return { client, currentRun, excelApproval, onSend, onRecovered, onRunStateChange, checkingRun: pendingLookups === undefined ? undefined : pendingLookups > 0 };
}
