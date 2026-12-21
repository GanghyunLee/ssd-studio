import { createContext, useContext, useState, useSyncExternalStore, type ReactNode } from "react";

export type BusyActivity = "running" | "awaiting_user";
export type AgentActivity = BusyActivity | "completed" | "failed" | "cancelled";

export interface AgentPanelActivity {
  status: AgentActivity;
  projectId: string;
  workspaceId: string;
  providerId: string;
  title?: string;
}

export function isBusy(status: AgentActivity | undefined): status is BusyActivity {
  return status === "running" || status === "awaiting_user";
}

/** Latest run for each conversation, independent of the mounted panel cache. */
export type AgentActivitySnapshot = ReadonlyMap<string, AgentPanelActivity>;

interface AgentActivityStore {
  get: () => AgentActivitySnapshot;
  subscribe: (listener: () => void) => () => void;
  /** Clear the entry when the conversation changes or its workspace/provider is removed. */
  report: (key: string, activity: AgentPanelActivity | null) => void;
}

export function createAgentActivityStore(): AgentActivityStore {
  let snapshot: AgentActivitySnapshot = new Map();
  const listeners = new Set<() => void>();
  return {
    get: () => snapshot,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    report: (key, activity) => {
      const previous = snapshot.get(key);
      if (previous?.status === activity?.status && previous?.title === activity?.title) return;
      const next = new Map(snapshot);
      if (activity) next.set(key, activity);
      else next.delete(key);
      snapshot = next;
      for (const listener of listeners) listener();
    },
  };
}

const AgentActivityContext = createContext<AgentActivityStore | null>(null);

/** Shares panel activity between the project tree and the agent header. */
export function AgentActivityProvider({ children }: { children: ReactNode }) {
  const [store] = useState(createAgentActivityStore);
  return <AgentActivityContext.Provider value={store}>{children}</AgentActivityContext.Provider>;
}

function useStore(): AgentActivityStore {
  const store = useContext(AgentActivityContext);
  if (!store) throw new Error("agent activity hooks must be used inside AgentActivityProvider");
  return store;
}

export function useAgentActivity(): AgentActivitySnapshot {
  const store = useStore();
  return useSyncExternalStore(store.subscribe, store.get);
}

export function useReportAgentActivity(): AgentActivityStore["report"] {
  return useStore().report;
}

/** Pending input takes priority over running; finished runs have no tree marker. */
export function combineAgentActivity(items: Iterable<AgentActivity | null>): BusyActivity | null {
  let running = false;
  for (const item of items) {
    if (item === "awaiting_user") return item;
    if (item === "running") running = true;
  }
  return running ? "running" : null;
}

export function workspaceAgentActivity(snapshot: AgentActivitySnapshot, workspaceId: string): BusyActivity | null {
  return combineAgentActivity(
    [...snapshot.values()].filter((item) => item.workspaceId === workspaceId).map((item) => item.status),
  );
}
