import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ApiError, type CreateProjectInput, type CreateWorktreeInput, type Project, type Workspace, type WorktreeRemoval } from "../api";
import { useStudioEvents } from "./events";
import { useApi } from "./StudioContext";
import { useResource, type Resource } from "./useResource";

export interface WorkspaceList {
  status: "loading" | "ready" | "error";
  data: Workspace[] | undefined;
  error: unknown;
}

export interface CheckoutWatch {
  target: Workspace;
  controller: AbortController;
  retryNow?: () => void;
}

interface CheckoutVerification {
  id: string;
  watch?: CheckoutWatch;
  signal: AbortSignal;
}

type WorkspaceReadMode = CheckoutVerification | "background" | "discovery" | { discover: string };

interface ProjectsContextValue {
  projects: Resource<Project[]>;
  /** Workspaces per project id, fetched for every registered project. */
  workspaces: Record<string, WorkspaceList>;
  latestWorkspaces: (projectId: string) => Workspace[] | undefined;
  reloadWorkspaces: (projectId: string, verification?: WorkspaceReadMode) => Promise<Workspace[]>;
  createProject: (input: CreateProjectInput) => Promise<Project>;
  renameProject: (projectId: string, name: string) => Promise<void>;
  deleteProject: (projectId: string) => Promise<void>;
  createWorktree: (projectId: string, input: CreateWorktreeInput) => Promise<Workspace>;
  removeWorktree: (
    projectId: string,
    workspaceId: string,
    options: { force?: boolean; closeTerminals?: boolean },
  ) => Promise<WorktreeRemoval>;
}

const ProjectsContext = createContext<ProjectsContextValue | null>(null);

interface WorkspaceRequest {
  controller: AbortController;
  result: Promise<Workspace[]>;
  verification?: CheckoutVerification;
  discover?: string;
  restart?: () => void;
  supersede: (next: Promise<Workspace[]>) => void;
}

interface WorkspaceReads {
  watches?: Map<CheckoutWatch, number>;
  pending: Map<string, WorkspaceRequest>;
  sequence: number;
  published: number;
  refreshAfter?: boolean;
  membership?: number;
  // Keep provisional roots for out-of-order probes, but never publish them to the UI.
  snapshot?: Workspace[];
  data?: Workspace[];
}

export function sameCheckout(a: Workspace, b: Workspace) {
  return a.id === b.id && a.checkout_root_id === b.checkout_root_id && a.kind === b.kind && a.branch === b.branch &&
    (a.branch !== null || a.head === b.head);
}

function cancelChangedChecks(reads: WorkspaceReads, sequence: number, entries: Workspace[]) {
  if (!reads.watches) return;
  for (const [watch, started] of reads.watches) {
    const target = watch.target;
    if (sequence < started) {
      // A previously requested listing can still supply a fresher probe for this root.
      const root = target.checkout_root_id;
      if (!root) continue;
      const before = reads.data?.find((entry) => entry.checkout_root_id === root);
      const after = entries.find((entry) => entry.checkout_root_id === root);
      if (!after || (after.path_revision ?? 0) <= (before?.path_revision ?? 0) || after.id === target.id) continue;
    }
    const current = entries.find((entry) => entry.id === target.id);
    if (current && !current.prunable && current.checkout_available !== false && sameCheckout(current, target)) continue;
    const error = new Error("대상 워크트리가 바뀌었습니다.");
    watch.controller.abort(error);
    const pending = reads.pending.get(target.id);
    if (!pending || pending.verification?.watch !== watch) continue;
    reads.pending.delete(target.id);
    // Settle even when the transport is stuck and does not observe cancellation.
    pending.supersede(Promise.reject(error));
    pending.controller.abort();
  }
}

// Independent checks cover different destinations. Only a newer list can replace the tree,
// but an older check can still supply availability for a checkout that hasn't changed.
function mergeCheck(reads: WorkspaceReads, sequence: number, data: Workspace[], id?: string) {
  const stale = sequence < reads.published;
  const base = stale ? reads.snapshot ?? reads.data ?? [] : data;
  const other = stale ? data : reads.data;
  if (!other) return base;
  return base.map((entry) => {
    // Compare probe order per root. A cached path retains its original revision.
    if (entry.checkout_root_id) {
      const newer = other.find((item) => item.checkout_root_id === entry.checkout_root_id);
      if (newer && (newer.path_revision ?? 0) > (entry.path_revision ?? 0)) {
        const mapped = { ...entry, id: newer.id, path: newer.path, path_revision: newer.path_revision };
        if (mapped.id !== entry.id) {
          mapped.checkout_available = sameCheckout(mapped, newer) && !newer.prunable ? newer.checkout_available : null;
        }
        entry = mapped;
      }
    }
    if (id === undefined || entry.prunable || (stale ? entry.id !== id : entry.id === id)) return entry;
    const verified = other.find((item) => sameCheckout(entry, item));
    if (verified?.checkout_available == null || verified.prunable) return entry;
    return { ...entry, checkout_available: verified.checkout_available };
  });
}

export function ProjectsProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const projects = useResource("projects", (signal) => api.listProjects(signal));
  const [workspaces, setWorkspaces] = useState<Record<string, WorkspaceList>>({});
  const requests = useRef(new Map<string, WorkspaceReads>());
  const manualReload = useRef(false);

  const latestWorkspaces = useCallback((projectId: string) => requests.current.get(projectId)?.data, []);

  const fetchWorkspaces = useCallback(
    (projectId: string, verification?: WorkspaceReadMode,
      manual = verification === undefined): Promise<Workspace[]> => {
      const reads: WorkspaceReads = requests.current.get(projectId) ?? { pending: new Map(), sequence: 0, published: 0 };
      if (verification === "background") {
        const active = [...reads.pending.values()].find((read) => !read.verification?.signal.aborted);
        if (active) {
          reads.refreshAfter = true;
          return active.result;
        }
        verification = undefined;
      }
      setWorkspaces((previous) => ({
        ...previous,
        [projectId]: {
          status: previous[projectId]?.data ? "ready" : "loading",
          data: previous[projectId]?.data,
          error: null,
        },
      }));
      requests.current.set(projectId, reads);

      const discoveryDeadline = verification && typeof verification === "object" && "discover" in verification
        ? AbortSignal.timeout(180_000) : undefined;

      function start(check?: CheckoutVerification, mode?: "discovery" | "refresh", discover?: string): Promise<Workspace[]> {
        const key = check?.id ?? (mode === "discovery" ? `discovery:${discover ?? ""}` : "");
        const sequence = ++reads.sequence;
        const watch = check?.watch;
        if (watch && !reads.watches?.has(watch)) {
          watch.controller.signal.throwIfAborted();
          reads.watches ??= new Map();
          reads.watches.set(watch, sequence);
          watch.controller.signal.addEventListener("abort", () => reads.watches?.delete(watch), { once: true });
        }
        const previous = reads.pending.get(key);
        const controller = new AbortController();
        const deadline = check?.signal ?? (discover ? discoveryDeadline : undefined);
        const signal = deadline ? AbortSignal.any([controller.signal, deadline]) : controller.signal;
        let supersede!: WorkspaceRequest["supersede"];
        const result = new Promise<Workspace[]>((resolve, reject) => {
          supersede = resolve;
          api.listWorkspaces(projectId, signal, check?.id, discover ?? (mode === "discovery")).then((data) => {
            if (requests.current.get(projectId) !== reads || reads.pending.get(key) !== request) return [];
            signal.throwIfAborted();
            if (sequence < (reads.membership ?? 0)) {
              reads.pending.delete(key);
              return check ? [] : reads.data ?? [];
            }
            const snapshot = mergeCheck(reads, sequence, data, mode === "refresh" || discover ? "" : check?.id);
            // A provisional root has no confirmed workspace path. Discover it separately.
            const merged = snapshot.filter((entry) => !entry.checkout_root_id || entry.path_revision !== 0);
            if ((check || discover) && merged.length < snapshot.length) reads.refreshAfter = true;
            reads.published = Math.max(reads.published, sequence);
            cancelChangedChecks(reads, sequence, merged);
            reads.snapshot = snapshot;
            reads.data = merged;
            setWorkspaces((previous) => ({ ...previous, [projectId]: { status: "ready", data: merged, error: null } }));
            reads.pending.delete(key);
            // Binding requires both this request's own observation and the latest snapshot.
            if (discover) {
              const observed = data.find((entry) => entry.id === discover);
              const current = merged.find((entry) => entry.id === discover);
              if (!observed || !current || observed.prunable || current.prunable ||
                  observed.checkout_available === false || current.checkout_available === false ||
                  !sameCheckout(observed, current)) {
                reads.refreshAfter = true;
                return [];
              }
            }
            if (check) {
              const verified = data.find((entry) => entry.id === key);
              const latest = merged.find((entry) => entry.id === key);
              if (!verified || !latest || verified.prunable || !verified.checkout_available ||
                  !sameCheckout(verified, latest) || latest.prunable || !latest.checkout_available) {
                throw new Error("대상 워크트리가 바뀌었습니다.");
              }
            }
            return merged;
          }).then(resolve, reject);
        });
        const request: WorkspaceRequest = { controller, supersede, verification: check, result, discover };
        if (discover) request.restart = () => { start(undefined, "discovery", discover); };
        reads.pending.set(key, request);
        previous?.supersede(result);
        previous?.controller.abort();
        result.catch((error: unknown) => {
          if (requests.current.get(projectId) !== reads || reads.pending.get(key) !== request) return;
          reads.pending.delete(key);
          if (check) {
            if (error instanceof ApiError && error.status === 409) reads.refreshAfter = true;
            return;
          }
          if (discover) reads.refreshAfter = true;
          if (sequence !== reads.sequence) return;
          setWorkspaces((previous) => ({
            ...previous,
            [projectId]: { status: "error", data: previous[projectId]?.data, error },
          }));
        }).then(() => {
          // A tool may have changed the checkout after the pending read took its snapshot.
          if (!reads.refreshAfter || requests.current.get(projectId) !== reads) return;
          if ([...reads.pending.values()].some((read) => !read.verification)) return;
          reads.refreshAfter = false;
          start(undefined, "refresh");
        });
        return result;
      }

      // Different targets keep independent deadlines. A manual refresh replaces each active
      // read with a new one for the same destination, retaining the original deadline.
      if (verification === "discovery") return start(undefined, "discovery");
      if (verification && "discover" in verification) return start(undefined, "discovery", verification.discover);
      if (verification) return start(verification);
      if (manual) {
        for (const watch of reads.watches?.keys() ?? []) watch.retryNow?.();
      }
      const checks = [...reads.pending.values()].flatMap(({ verification: check }) =>
        check && !check.signal.aborted ? [check] : []);
      for (const check of checks) start(check);
      // Target checks can reuse sibling paths. An explicit refresh must rediscover them.
      return start(undefined, checks.length ? "refresh" : undefined);
    },
    [api],
  );

  // Every (re)loaded project list refreshes all workspace lists; removed projects are dropped.
  useEffect(() => {
    const manual = manualReload.current;
    manualReload.current = false;
    if (projects.error) return;
    if (!projects.data) return;
    const ids = new Set(projects.data.map((project) => project.id));
    for (const [id, request] of requests.current) {
      if (ids.has(id)) continue;
      requests.current.delete(id);
      for (const watch of request.watches?.keys() ?? []) watch.controller.abort(new Error("프로젝트가 삭제되었습니다."));
      for (const pending of request.pending.values()) pending.controller.abort();
    }
    setWorkspaces((previous) =>
      Object.fromEntries(Object.entries(previous).filter(([id]) => ids.has(id))),
    );
    for (const id of ids) fetchWorkspaces(id, undefined, manual);
  }, [projects.data, projects.error, fetchWorkspaces]);

  const { reload } = projects;
  useStudioEvents(["projects_changed"], reload);
  const visibleProjects = useMemo(() => ({
    ...projects,
    reload: () => { manualReload.current = true; reload(); },
  }), [projects, reload]);

  const publishMembership = useCallback((projectId: string, id: string, added?: Workspace) => {
    const reads: WorkspaceReads = requests.current.get(projectId) ?? { pending: new Map(), sequence: 0, published: 0 };
    requests.current.set(projectId, reads);
    reads.membership = ++reads.sequence;
    reads.published = reads.membership;
    const data = (reads.data ?? []).filter((item) => item.id !== id);
    if (added) data.push(added);
    cancelChangedChecks(reads, reads.membership, data);
    reads.snapshot = data;
    reads.data = data;
    // Reissue targeted reads after a local membership change. Never resurrect a
    // removed target, even if a new checkout later reuses the same path.
    for (const [key, request] of [...reads.pending]) {
      if (!request.discover) continue;
      if (request.discover === id) {
        reads.pending.delete(key);
        request.supersede(Promise.resolve([]));
        request.controller.abort();
      } else {
        request.restart?.();
      }
    }
    setWorkspaces((previous) => ({ ...previous, [projectId]: { status: "ready", data, error: null } }));
  }, []);

  const value = useMemo<ProjectsContextValue>(
    () => ({
      projects: visibleProjects,
      workspaces,
      latestWorkspaces,
      reloadWorkspaces: fetchWorkspaces,
      createProject: async (input) => {
        const project = await api.createProject(input);
        reload();
        return project;
      },
      renameProject: async (projectId, name) => {
        await api.renameProject(projectId, name);
        reload();
      },
      deleteProject: async (projectId) => {
        await api.deleteProject(projectId);
        reload();
      },
      createWorktree: async (projectId, input) => {
        const workspace = await api.createWorktree(projectId, input);
        // List it right away: callers select it next, and a selection that is missing from a
        // loaded list is dropped as stale before the refetch below would have arrived.
        publishMembership(projectId, workspace.id, workspace);
        fetchWorkspaces(projectId, undefined, false);
        return workspace;
      },
      removeWorktree: async (projectId, workspaceId, options) => {
        const result = await api.removeWorktree(projectId, workspaceId, options);
        publishMembership(projectId, workspaceId);
        fetchWorkspaces(projectId, undefined, false);
        return result;
      },
    }),
    [api, visibleProjects, workspaces, latestWorkspaces, fetchWorkspaces, publishMembership, reload],
  );

  return <ProjectsContext.Provider value={value}>{children}</ProjectsContext.Provider>;
}

/**
 * Whether the lists confirm that a workspace no longer exists: its project was unregistered, or
 * the latest successful listing of the project's workspaces lacks it (worktree removed). A list
 * that is loading or failed to refresh confirms nothing.
 */
export function isWorkspaceGone(
  projects: Resource<Project[]>,
  workspaces: Record<string, WorkspaceList>,
  projectId: string,
  workspaceId: string,
): boolean {
  if (!projects.data) return false;
  if (!projects.data.some((project) => project.id === projectId)) return true;
  const list = workspaces[projectId];
  if (list?.status !== "ready" || !list.data) return false;
  return !list.data.some((workspace) => workspace.id === workspaceId);
}

export function useProjects(): ProjectsContextValue {
  const context = useContext(ProjectsContext);
  if (!context) throw new Error("useProjects must be used inside ProjectsProvider");
  return context;
}
