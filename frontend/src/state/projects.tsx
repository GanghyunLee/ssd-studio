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
import type { CreateProjectInput, CreateWorktreeInput, Project, Workspace, WorktreeRemoval } from "../api";
import { useStudioEvents } from "./events";
import { useApi } from "./StudioContext";
import { useResource, type Resource } from "./useResource";

export interface WorkspaceList {
  status: "loading" | "ready" | "error";
  data: Workspace[] | undefined;
  error: unknown;
}

interface ProjectsContextValue {
  projects: Resource<Project[]>;
  /** Workspaces per project id, fetched for every registered project. */
  workspaces: Record<string, WorkspaceList>;
  reloadWorkspaces: (projectId: string) => void;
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

export function ProjectsProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const projects = useResource("projects", (signal) => api.listProjects(signal));
  const [workspaces, setWorkspaces] = useState<Record<string, WorkspaceList>>({});
  const requestIds = useRef(new Map<string, number>());

  const fetchWorkspaces = useCallback(
    (projectId: string) => {
      const requestId = (requestIds.current.get(projectId) ?? 0) + 1;
      requestIds.current.set(projectId, requestId);
      setWorkspaces((previous) => ({
        ...previous,
        [projectId]: {
          status: previous[projectId]?.data ? "ready" : "loading",
          data: previous[projectId]?.data,
          error: null,
        },
      }));
      api.listWorkspaces(projectId).then(
        (data) => {
          if (requestIds.current.get(projectId) !== requestId) return;
          setWorkspaces((previous) => ({ ...previous, [projectId]: { status: "ready", data, error: null } }));
        },
        (error: unknown) => {
          if (requestIds.current.get(projectId) !== requestId) return;
          setWorkspaces((previous) => ({
            ...previous,
            [projectId]: { status: "error", data: previous[projectId]?.data, error },
          }));
        },
      );
    },
    [api],
  );

  // Every (re)loaded project list refreshes all workspace lists; removed projects are dropped.
  useEffect(() => {
    if (!projects.data) return;
    const ids = new Set(projects.data.map((project) => project.id));
    setWorkspaces((previous) =>
      Object.fromEntries(Object.entries(previous).filter(([id]) => ids.has(id))),
    );
    for (const id of ids) fetchWorkspaces(id);
  }, [projects.data, fetchWorkspaces]);

  const { reload } = projects;
  useStudioEvents(["projects_changed"], reload);

  const value = useMemo<ProjectsContextValue>(
    () => ({
      projects,
      workspaces,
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
        setWorkspaces((previous) => {
          const current = previous[projectId];
          const others = (current?.data ?? []).filter((item) => item.id !== workspace.id);
          return { ...previous, [projectId]: { status: "ready", data: [...others, workspace], error: null } };
        });
        fetchWorkspaces(projectId);
        return workspace;
      },
      removeWorktree: async (projectId, workspaceId, options) => {
        const result = await api.removeWorktree(projectId, workspaceId, options);
        fetchWorkspaces(projectId);
        return result;
      },
    }),
    [api, projects, workspaces, fetchWorkspaces, reload],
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
