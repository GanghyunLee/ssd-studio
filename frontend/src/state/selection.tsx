import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useState,
  type Dispatch,
  type ReactNode,
} from "react";
import type { Project, Terminal, VmTarget, Workspace } from "../api";
import { useProjects } from "./projects";
import {
  initialSelection,
  parseSelection,
  pickActiveTerminal,
  selectionReducer,
  terminalScope,
  type SelectionAction,
  type SelectionState,
} from "./selectionReducer";
import { readStored, writeStored } from "./storage";
import { useTerminals } from "./terminals";
import { terminalsForWorkspace } from "./terminalsReducer";

const STORAGE_KEY = "selection";

export interface VmTab {
  id: string;
  target: VmTarget;
  name: string;
  machineId: string | null;
  vmId: string | null;
}

type TerminalView = "terminal" | "manager" | "create" | VmTab;

interface SelectionContextValue {
  terminalView: TerminalView;
  setTerminalView: (view: TerminalView) => void;
  state: SelectionState;
  dispatch: Dispatch<SelectionAction>;
  activeProject: Project | null;
  activeWorkspace: Workspace | null;
  /** Terminals shown in the tab strip (active workspace + sessions without an existing workspace). */
  visibleTerminals: Terminal[];
  activeTerminal: Terminal | null;
  selectTerminal: (terminalId: string) => void;
}

const SelectionContext = createContext<SelectionContextValue | null>(null);

export function SelectionProvider({ children }: { children: ReactNode }) {
  // A VM view must never supply a background shell to the agent.
  const [terminalView, setTerminalView] = useState<TerminalView>("terminal");
  const [state, dispatch] = useReducer(
    selectionReducer,
    undefined,
    () => readStored(STORAGE_KEY, parseSelection) ?? initialSelection,
  );
  const { projects, workspaces } = useProjects();
  const terminals = useTerminals();

  useEffect(() => writeStored(STORAGE_KEY, state), [state]);

  const activeProject = projects.data?.find((project) => project.id === state.projectId) ?? null;
  const workspaceList = state.projectId ? workspaces[state.projectId] : undefined;
  const activeWorkspace =
    workspaceList?.data?.find((workspace) => workspace.id === state.workspaceId) ?? null;

  // Drop a selection whose project or workspace no longer exists (once the lists are known).
  useEffect(() => {
    if (!state.projectId) return;
    if (projects.status === "ready" && projects.data && !activeProject) {
      dispatch({ type: "forgetProject", projectId: state.projectId });
    } else if (workspaceList?.status === "ready" && !activeWorkspace) {
      dispatch({ type: "clearWorkspace" });
    }
  }, [state.projectId, projects.status, projects.data, activeProject, workspaceList?.status, activeWorkspace]);

  // Every workspace id, or null while any project's list is still loading.
  const knownWorkspaceIds = useMemo(() => {
    if (!projects.data) return null;
    const ids = new Set<string>();
    for (const project of projects.data) {
      const list = workspaces[project.id];
      if (!list || list.status === "loading") return null;
      for (const workspace of list.data ?? []) ids.add(workspace.id);
    }
    return ids;
  }, [projects.data, workspaces]);

  const scope = terminalScope(activeWorkspace?.id ?? null);
  const visibleTerminals = useMemo(
    () => terminalsForWorkspace(terminals.terminals, activeWorkspace?.id ?? null, knownWorkspaceIds),
    [terminals.terminals, activeWorkspace?.id, knownWorkspaceIds],
  );
  const activeTerminal = terminalView === "terminal"
    ? pickActiveTerminal(visibleTerminals, state.terminalByScope[scope])
    : null;

  const value = useMemo<SelectionContextValue>(
    () => ({
      state,
      dispatch,
      activeProject,
      activeWorkspace,
      visibleTerminals,
      activeTerminal,
      terminalView,
      setTerminalView,
      selectTerminal: (terminalId) => {
        setTerminalView("terminal");
        dispatch({ type: "selectTerminal", scope, terminalId });
      },
    }),
    [state, activeProject, activeWorkspace, visibleTerminals, activeTerminal, terminalView, scope],
  );
  return <SelectionContext.Provider value={value}>{children}</SelectionContext.Provider>;
}

export function useSelection(): SelectionContextValue {
  const context = useContext(SelectionContext);
  if (!context) throw new Error("useSelection must be used inside SelectionProvider");
  return context;
}
