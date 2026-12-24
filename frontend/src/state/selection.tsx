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
import type { Environment, Project, Terminal, VmTarget, Workspace } from "../api";
import { useEnvironments } from "./catalog";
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

type TerminalView = "terminal" | "pc" | "manager" | "create" | VmTab;

interface PcGroup {
  host: Environment;
  terminals: Terminal[];
}

interface SelectionContextValue {
  terminalView: TerminalView;
  setTerminalView: (view: TerminalView) => void;
  state: SelectionState;
  dispatch: Dispatch<SelectionAction>;
  activeProject: Project | null;
  activeWorkspace: Workspace | null;
  /** All terminals in scope, before filtering by host. */
  visibleTerminals: Terminal[];
  pcs: PcGroup[];
  selectedPc: PcGroup | null;
  selectPc: (environmentId: string) => void;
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
  const { data: environments } = useEnvironments();
  const [hostByScope, setHostByScope] = useState<Record<string, string>>({});
  const [terminalByPc, setTerminalByPc] = useState<Record<string, string>>({});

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
  const tab = pickActiveTerminal(visibleTerminals, state.terminalByScope[scope]);
  const pcs = useMemo(() => {
    const groups = new Map<string, PcGroup>();
    for (const host of environments ?? []) {
      if (host.kind === "ssh") groups.set(host.id, { host, terminals: [] });
    }
    for (const terminal of visibleTerminals) groups.get(terminal.environment.id)?.terminals.push(terminal);
    return [...groups.values()];
  }, [environments, visibleTerminals]);
  const selectedPc = pcs.find(({ host }) => host.id === (hostByScope[scope] ?? tab?.environment.id)) ?? pcs[0] ?? null;
  const pcId = selectedPc?.host.id;
  const pcKey = `${scope}/${pcId}`;
  const activeTerminal = terminalView === "terminal" ? tab
    : terminalView === "pc" && selectedPc
      ? pickActiveTerminal(selectedPc.terminals, terminalByPc[pcKey] ?? tab?.id)
      : null;

  // Remember implicit selections too, including the first visit and fallback after a close.
  useEffect(() => {
    if (terminalView !== "pc" || !pcId) return;
    if (hostByScope[scope] !== pcId) setHostByScope((previous) => ({ ...previous, [scope]: pcId }));
    if (activeTerminal && terminalByPc[pcKey] !== activeTerminal.id) {
      setTerminalByPc((previous) => ({ ...previous, [pcKey]: activeTerminal.id }));
    }
  }, [terminalView, pcId, scope, hostByScope, activeTerminal, pcKey, terminalByPc]);

  const value = useMemo<SelectionContextValue>(
    () => ({
      state,
      dispatch,
      activeProject,
      activeWorkspace,
      visibleTerminals,
      pcs,
      selectedPc,
      selectPc: (id) => setHostByScope((previous) => ({ ...previous, [scope]: id })),
      activeTerminal,
      terminalView,
      setTerminalView,
      selectTerminal: (terminalId) => {
        if (terminalView === "pc") {
          setTerminalByPc((previous) => ({ ...previous, [pcKey]: terminalId }));
          return;
        }
        setTerminalView("terminal");
        dispatch({ type: "selectTerminal", scope, terminalId });
      },
    }),
    [state, activeProject, activeWorkspace, visibleTerminals, pcs, selectedPc, pcKey, activeTerminal, terminalView, scope],
  );
  return <SelectionContext.Provider value={value}>{children}</SelectionContext.Provider>;
}

/** Dev shows the same shell in the tab strip, header and chat, without losing SSD's VM selection. */
export function useSelection(dev = false): SelectionContextValue {
  const context = useContext(SelectionContext);
  return useMemo<SelectionContextValue>(() => {
    if (!context) throw new Error("useSelection must be used inside SelectionProvider");
    if (!dev) return context;
    const visibleTerminals = context.visibleTerminals.filter((terminal) => terminal.vm_id == null);
    const pcs = context.pcs.map(({ host, terminals }) => ({
      host,
      terminals: terminals.filter((terminal) => terminal.vm_id == null),
    }));
    const selectedPc = pcs.find(({ host }) => host.id === context.selectedPc?.host.id) ?? null;
    const terminalView = context.terminalView === "pc" ? "pc" : "terminal";
    const scope = terminalScope(context.activeWorkspace?.id ?? null);
    const activeTerminal = pickActiveTerminal(
      terminalView === "pc" ? selectedPc?.terminals ?? [] : visibleTerminals,
      context.activeTerminal?.id ?? context.state.terminalByScope[scope],
    );
    return { ...context, visibleTerminals, pcs, selectedPc, terminalView, activeTerminal };
  }, [context, dev]);
}
