import type { SessionSummary } from "@agent-loom/chat-ui";
import { useMemo, useRef, useState } from "react";

interface ConversationHistory {
  version: number;
  // Preserve the server's newest-first order, including untitled conversations.
  titles: ReadonlyMap<string, string | undefined>;
}

// Transfers keep their original panel key until a new session is assigned.
const panelScope = (key: string) => key.split("/", 2).join("/");

export function useConversationHistory(sessions: Record<string, string>) {
  const [histories, setHistories] = useState<Record<string, ConversationHistory>>({});
  const historyVersion = useRef(0);

  // A session may appear under different providers or workspaces. Keep the first
  // matching panel in storage order, as when reopening from the history dialog.
  const panels = useMemo(() => {
    const scopes = new Map<string, Map<string, string>>();
    for (const [key, id] of Object.entries(sessions)) {
      const scope = panelScope(key);
      let entries = scopes.get(scope);
      if (!entries) {
        entries = new Map();
        scopes.set(scope, entries);
      }
      if (!entries.has(id)) entries.set(id, key);
    }
    return scopes;
  }, [sessions]);
  const conversationInScope = (scope: string, id: string) => panels.get(scope)?.get(id);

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

  function removeHistory(scope: string, sessionId: string) {
    const version = ++historyVersion.current;
    setHistories((previous) => {
      const titles = new Map(previous[scope]?.titles);
      titles.delete(sessionId);
      return { ...previous, [scope]: { version, titles } };
    });
  }

  const savedTitle = (key: string) => {
    const id = sessions[key];
    if (!id) return undefined;
    // During transfer the saved history still belongs to the source conversation.
    const scope = panelScope(key);
    return histories[scope]?.titles.get(id) ?? `대화 ${id.slice(0, 8)}`;
  };
  return { histories, conversationInScope, beginHistoryLoad, removeHistory, savedTitle };
}
