import type { AgentEvent } from "@agent-loom/chat-ui";

export interface ExcelAutoApproval {
  bookId: string;
  resultId: string;
  sessionId: string;
  runId: string;
}

export type ExcelPermission = "manual" | "auto";

export function supportsExcelAutoApproval(kind: string) {
  return kind === "claude" || kind === "codex" || kind === "local";
}

type ExcelToolEvent = Extract<AgentEvent, { type: "tool_call_completed" }>;

function completedReview(event: ExcelToolEvent) {
  if (event.is_error || event.tool_name !== "excel_plan") return false;
  try {
    const data = JSON.parse(event.content);
    return data?.run_status === "completed" && typeof data.child_session_id === "string" &&
      !!data.child_session_id && typeof data.child_run_id === "string" && !!data.child_run_id &&
      !("error" in data || "result_id" in data || "change" in data);
  } catch {
    return false;
  }
}

export interface ExcelToolResult {
  resultId: string;
  change: boolean;
  internal: boolean;
}

export function excelToolResult(event: ExcelToolEvent): ExcelToolResult | null {
  if (event.is_error || (event.tool_name !== "excel_plan" && event.tool_name !== "mcp__host__excel_plan")) return null;
  try {
    const payload: unknown = JSON.parse(event.content);
    if (payload && typeof payload === "object" && "result_id" in payload &&
      typeof payload.result_id === "string" && payload.result_id.length > 0) {
      const metadata = "preview" in payload && (payload.preview === "sheets" || payload.preview === "columns");
      return {
        resultId: payload.result_id,
        change: !metadata && "change" in payload && payload.change === true,
        internal: metadata && !("show_metadata" in payload && payload.show_metadata === true),
      };
    }
  } catch {
    // An invalid tool result cannot authorize a change.
  }
  return null;
}

/** A resumed stream cannot grant approval. This follows only the original send's event stream. */
export async function* followExcelApproval(
  events: AsyncIterable<AgentEvent>,
  signal: AbortSignal | undefined,
  sessionId: string,
  approve: (resultId: string, runId: string) => void,
): AsyncGenerator<AgentEvent> {
  let runId: string | undefined;
  let resultId: string | undefined;
  let valid = true;
  const pending = new Set<string>();
  const reviews = new Set<string>();
  const superseded = new Set<string>();
  const calls = new Map<string, string>();
  for await (const event of events) {
    if (signal?.aborted) return;
    if (event.type === "run_started") {
      if (runId || event.session_id !== sessionId || !event.run_id) valid = false;
      runId = event.run_id;
    } else if (!runId || runId !== event.run_id || ("session_id" in event && event.session_id !== sessionId)) {
      valid = false;
    } else if (event.type === "run_steered") {
      resultId = undefined;
      for (const callId of pending) superseded.add(callId);
    } else if (event.type === "tool_call_started") {
      if (!calls.has(event.call_id)) pending.add(event.call_id);
      if (event.tool_name === "excel_plan") {
        try {
          if (JSON.parse(event.arguments)?.action === "review") reviews.add(event.call_id);
        } catch {
          valid = false;
        }
      }
    } else if (event.type === "tool_call_completed") {
      pending.delete(event.call_id);
      const result = excelToolResult(event);
      const previous = calls.get(event.call_id);
      const recognized = reviews.has(event.call_id) ? completedReview(event) : !!result;
      if (!recognized || !event.call_id || (previous !== undefined && previous !== event.content)) valid = false;
      else if (previous === undefined) {
        calls.set(event.call_id, event.content);
        if (!superseded.has(event.call_id)) resultId = result?.change ? result.resultId : undefined;
      }
    } else if (event.type === "run_completed" && valid && resultId && !pending.size) {
      approve(resultId, runId);
      valid = false;
    } else if (event.type === "run_failed" || event.type === "run_cancelled") {
      valid = false;
    }
    yield event;
  }
}
