import { createHttpAgentClient, type AgentClient, type AgentEvent, type SessionSummary } from "@agent-loom/chat-ui";
import { useLayoutEffect, useMemo, useRef } from "react";
import type { AgentActivity } from "../../state/agentActivity";
import { useProviderModels } from "../../state/catalog";
import { useStudioDeps } from "../../state/StudioContext";
import { followExcelApproval, type ExcelAutoApproval } from "../excel/excelApproval";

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

interface ChatClientOptions {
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
  baseUrl, isolated, isDb, isCodex, providerId, runtimeBusy, onActivity, onSessionListStart,
}: ChatClientOptions) {
  const models = useProviderModels(providerId);
  const busyRef = useRef(runtimeBusy);
  useLayoutEffect(() => { busyRef.current = runtimeBusy; }, [runtimeBusy]);
  useLayoutEffect(() => runtimeBusy ? models.hold(baseUrl) : undefined, [runtimeBusy, models, baseUrl]);
  const { fetch: fetchOverride, session } = useStudioDeps();
  const onActivityRef = useRef(onActivity);
  const onSessionListStartRef = useRef(onSessionListStart);
  const runTitle = useRef<string | undefined>(undefined);
  useLayoutEffect(() => {
    onActivityRef.current = onActivity;
    return () => { onActivityRef.current = undefined; };
  }, [onActivity]);
  useLayoutEffect(() => {
    onSessionListStartRef.current = onSessionListStart;
  }, [onSessionListStart]);

  const currentRun = useRef<{
    session: string;
    id?: string;
    handledCalls?: Set<string>;
  } | null>(null);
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
        currentRun.current = {
          session: id,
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
      const shared = await Promise.resolve(models.forRuntime(baseUrl)).catch((error: unknown) => {
        // The shared lookup may have raced a YAML save while this workspace kept
        // the previous runtime. Its mounted catalog still owns the active run.
        if (!isCodex && busyRef.current && base.getRuntime) return base.getRuntime(signal);
        throw error;
      });
      const info = "previous_mounts" in shared && shared.previous_mounts?.includes(baseUrl) && base.getRuntime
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
      client.compact = (id, input, signal) => trackStream(compact(id, input, signal), signal, publish);
    }
    const resumeRun = base.resumeRun;
    if (resumeRun) {
      client.resumeRun = (id, runId, input, signal) => {
        if (isolated) currentRun.current = { session: id, id: runId, handledCalls: new Set() };
        return trackStream(resumeRun(id, runId, input, signal), signal, publish);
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
  }, [fetchAgent, baseUrl, isolated, isDb, isCodex, models]);

  return { client, currentRun, excelApproval };
}
