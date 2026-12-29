import { createContext, useContext, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";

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
      if (previous?.status === activity?.status && previous?.title === activity?.title &&
          previous?.workspaceId === activity?.workspaceId) return;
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

// Both agents can run in the same workspace. Keep their conversation keys local to each sidebar.
const DEV_PREFIX = "dev:";

export function useAgentActivity(dev?: boolean): AgentActivitySnapshot {
  const store = useStore();
  const all = useSyncExternalStore(store.subscribe, store.get);
  return useMemo(() => {
    if (dev === undefined) return all;
    const scoped = new Map<string, AgentPanelActivity>();
    for (const [key, item] of all) {
      if (key.startsWith(DEV_PREFIX) === dev) scoped.set(dev ? key.slice(DEV_PREFIX.length) : key, item);
    }
    return scoped;
  }, [all, dev]);
}

export function useReportAgentActivity(dev = false): AgentActivityStore["report"] {
  const store = useStore();
  return useMemo(() => dev ? (key, value) => store.report(DEV_PREFIX + key, value) : store.report, [store, dev]);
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
