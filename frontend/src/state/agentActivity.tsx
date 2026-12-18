import { createContext, useContext, useState, useSyncExternalStore, type ReactNode } from "react";

/** What an agent panel is doing; idle panels are not tracked. */
export interface AgentActivity {
  /** A run is in progress (from `run_started` or the start of the stream to its end). */
  running: boolean;
  /** The run waits for the user to allow or deny a tool call. */
  awaitingApproval: boolean;
}

export interface AgentPanelActivity extends AgentActivity {
  workspaceId: string;
  providerId: string;
}

/** Busy panels by panel key (`<workspace>/<provider>`). */
export type AgentActivitySnapshot = ReadonlyMap<string, AgentPanelActivity>;

interface AgentActivityStore {
  get: () => AgentActivitySnapshot;
  subscribe: (listener: () => void) => () => void;
  /** Records a panel's activity; `null` or an idle activity removes it. */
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
      const busy = activity && (activity.running || activity.awaitingApproval) ? activity : null;
      const current = snapshot.get(key);
      if (!busy && !current) return;
      if (
        busy &&
        current &&
        current.running === busy.running &&
        current.awaitingApproval === busy.awaitingApproval &&
        current.workspaceId === busy.workspaceId &&
        current.providerId === busy.providerId
      ) {
        return;
      }
      const next = new Map(snapshot);
      if (busy) next.set(key, { ...busy });
      else next.delete(key);
      snapshot = next;
      for (const listener of listeners) listener();
    },
  };
}

const AgentActivityContext = createContext<AgentActivityStore | null>(null);

/** Shares which agent panels are busy, so hidden ones can be pointed out (tree, agent header). */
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

/** Several activities as one (busy if any is); `null` when none is busy. */
export function combineAgentActivity(items: Iterable<AgentActivity | null>): AgentActivity | null {
  let running = false;
  let awaitingApproval = false;
  for (const item of items) {
    running ||= item?.running ?? false;
    awaitingApproval ||= item?.awaitingApproval ?? false;
  }
  return running || awaitingApproval ? { running, awaitingApproval } : null;
}

/** The combined activity of a workspace's panels (all providers); `null` when none is busy. */
export function workspaceAgentActivity(snapshot: AgentActivitySnapshot, workspaceId: string): AgentActivity | null {
  return combineAgentActivity([...snapshot.values()].filter((activity) => activity.workspaceId === workspaceId));
}
