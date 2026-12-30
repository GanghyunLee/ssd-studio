import { createContext, useContext, useLayoutEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";
import type { AgentProvider } from "../api";

export type BusyActivity = "running" | "awaiting_user";
export type AgentActivity = BusyActivity | "completed" | "failed" | "cancelled";

export const TASK_STATES = {
  running: "실행 중",
  awaiting_user: "응답 대기",
  completed: "완료",
  failed: "실패",
  cancelled: "취소",
};

export function taskTitle(title?: string, fallback?: string) {
  return title ?? fallback ?? "새 대화";
}

export interface AgentPanelActivity {
  status: AgentActivity;
  projectId: string;
  workspaceId: string;
  provider: Pick<AgentProvider, "id" | "kind" | "label">;
  title?: string;
  fallbackTitle?: string;
}

export function isBusy(status: AgentActivity | undefined): status is BusyActivity {
  return status === "running" || status === "awaiting_user";
}

/** Latest run for each conversation, independent of the mounted panel cache. */
export type AgentActivitySnapshot = ReadonlyMap<string, AgentPanelActivity>;

interface AgentActivityStore {
  openers: Map<boolean, (key: string) => void>;
  get: () => AgentActivitySnapshot;
  subscribe: (listener: () => void) => () => void;
  /** Clear the entry when the conversation changes or its workspace/provider is removed. */
  report: (key: string, activity: AgentPanelActivity | null | ((current: AgentPanelActivity) => AgentPanelActivity)) => void;
}

export function createAgentActivityStore(): AgentActivityStore {
  let snapshot: AgentActivitySnapshot = new Map();
  const listeners = new Set<() => void>();
  return {
    openers: new Map(),
    get: () => snapshot,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    report: (key, update) => {
      const previous = snapshot.get(key);
      const activity = typeof update === "function" ? previous && update(previous) : update;
      if (previous?.status === activity?.status && previous?.title === activity?.title &&
          previous?.fallbackTitle === activity?.fallbackTitle &&
          previous?.provider.label === activity?.provider.label && previous?.provider.kind === activity?.provider.kind &&
          previous?.projectId === activity?.projectId && previous?.provider.id === activity?.provider.id &&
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

/** Resolve a tree click against the owning sidebar's current tasks, including worktree transfers. */
export function useRegisterAgentOpener(dev: boolean, open: (key: string) => void) {
  const { openers } = useStore();
  useLayoutEffect(() => {
    openers.set(dev, open);
    return () => { openers.delete(dev); };
  }, [openers, dev, open]);
}

export interface BusyAgentTask extends AgentPanelActivity {
  key: string;
  dev: boolean;
  status: BusyActivity;
  open: () => void;
}

export function useBusyAgentTasks(): BusyAgentTask[] {
  const activity = useAgentActivity();
  const { openers } = useStore();
  return useMemo(() => [...activity].flatMap(([key, item]) => {
    if (!isBusy(item.status)) return [];
    const dev = key.startsWith(DEV_PREFIX);
    const open = () => openers.get(dev)?.(dev ? key.slice(DEV_PREFIX.length) : key);
    return [{ ...item, title: taskTitle(item.title, item.fallbackTitle), status: item.status, key, dev, open }];
  }), [activity, openers]);
}
