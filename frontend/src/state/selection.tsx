import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useReducer,
  useState,
  type Dispatch,
  type ReactNode,
} from "react";
import type { Environment, Project, Terminal, VmTarget, Workspace } from "../api";
import { ArtifactsProvider } from "./artifacts";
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
  id: string;
  registered: boolean;
  host: Environment | null;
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
  selectTerminal: (terminal: Terminal) => void;
}

const DevSelectionContext = createContext<SelectionContextValue | null>(null);
const SelectionContext = createContext<SelectionContextValue | null>(null);

type PcTarget = { id: string; version: string | null };
type PcSelections = Record<string, PcTarget[] | null>;
const PcTargetsContext = createContext<{
  selections: PcSelections;
  setSelections: Dispatch<React.SetStateAction<PcSelections>>;
  pending: Map<string, string>;
  setPending: Dispatch<React.SetStateAction<Map<string, string>>>;
} | null>(null);

export function usePcTargets(workspaceId: string) {
  const context = useContext(PcTargetsContext);
  const environments = useEnvironments();
  const panel = useId();
  const setPending = context?.setPending;
  const setOutstanding = useCallback((outstanding: boolean) => {
    setPending?.((prev) => {
      if (outstanding ? prev.get(panel) === workspaceId : !prev.has(panel)) return prev;
      const next = new Map(prev);
      if (outstanding) next.set(panel, workspaceId);
      else next.delete(panel);
      return next;
    });
  }, [panel, setPending, workspaceId]);
  if (!context) throw new Error("usePcTargets must be used inside SelectionProvider");
  const locked = [...context.pending.values()].includes(workspaceId);
  const { selections, setSelections } = context;
  const pcTargets = selections[workspaceId] ?? null;
  const stale = !!pcTargets?.some(({ id, version }) => {
    const host = environments.byId?.get(id);
    return environments.status !== "ready" || host?.kind !== "ssh" || !host.available ||
      (host.connection_version ?? null) !== version;
  });
  function setPcTargets(targets: PcTarget[] | null) {
    if (locked) return;
    setSelections((previous) => ({ ...previous, [workspaceId]: targets }));
  }
  return { pcTargets, stale, setPcTargets, locked, setOutstanding };
}

function pcIdFor(terminal: Terminal) {
  return terminal.environment.kind === "ssh" ? terminal.environment.id : "local";
}

export function SelectionProvider({ children }: { children: ReactNode }) {
  // A VM view must never supply a background shell to the agent.
  const [terminalView, setTerminalView] = useState<TerminalView>("pc");
  const [selections, setSelections] = useState<PcSelections>({});
  const [pending, setPending] = useState(() => new Map<string, string>());
  const targets = useMemo(() => ({ selections, setSelections, pending, setPending }), [selections, pending]);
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
    } else if (state.workspaceId && workspaceList?.status === "ready" && !activeWorkspace) {
      dispatch({ type: "clearWorkspace", projectId: state.projectId, workspaceId: state.workspaceId });
    }
  }, [state.projectId, state.workspaceId, projects.status, projects.data, activeProject, workspaceList?.status, activeWorkspace]);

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
    groups.set("local", { id: "local", registered: true, host: null, terminals: [] });
    for (const host of environments ?? []) {
      if (host.kind === "ssh") groups.set(host.id, { id: host.id, registered: true, host, terminals: [] });
    }
    for (const terminal of visibleTerminals) {
      const id = pcIdFor(terminal);
      const group = groups.get(id);
      if (group) group.terminals.push(terminal);
      else groups.set(id, { id, registered: false, host: terminal.environment, terminals: [terminal] });
    }
    return [...groups.values()];
  }, [environments, visibleTerminals]);
  const selectedPc = pcs.find(({ id }) => id === hostByScope[scope])
    ?? pcs.find(({ id }) => tab && id === pcIdFor(tab)) ?? pcs[0]!;
  const pcId = selectedPc.id;
  const pcKey = `${scope}/${pcId}`;
  const activeTerminal = terminalView === "pc"
    ? pickActiveTerminal(selectedPc.terminals, terminalByPc[pcKey] ?? tab?.id)
    : null;

  useEffect(() => {
    if (!activeTerminal) return;
    if (hostByScope[scope] !== pcId) setHostByScope((previous) => ({ ...previous, [scope]: pcId }));
    if (terminalByPc[pcKey] !== activeTerminal.id) {
      setTerminalByPc((previous) => ({ ...previous, [pcKey]: activeTerminal.id }));
    }
  }, [pcId, scope, hostByScope, activeTerminal, pcKey, terminalByPc]);

  const value = useMemo<SelectionContextValue>(
    () => ({
      state,
      dispatch,
      activeProject,
      activeWorkspace,
      visibleTerminals,
      pcs,
      selectedPc,
      selectPc: (id) => {
        setTerminalView("pc");
        setHostByScope((previous) => ({ ...previous, [scope]: id }));
      },
      activeTerminal,
      terminalView,
      setTerminalView,
      selectTerminal: (terminal) => {
        const id = pcIdFor(terminal);
        setTerminalView("pc");
        setHostByScope((previous) => ({ ...previous, [scope]: id }));
        setTerminalByPc((previous) => ({ ...previous, [`${scope}/${id}`]: terminal.id }));
      },
    }),
    [state, activeProject, activeWorkspace, visibleTerminals, pcs, selectedPc, activeTerminal, terminalView, scope],
  );
  const devTerminals = useMemo(() => visibleTerminals.filter((item) => item.vm_id == null), [visibleTerminals]);
  const devValue = useMemo<SelectionContextValue>(() => ({
    ...value,
    visibleTerminals: devTerminals,
    terminalView: "terminal",
    activeTerminal: pickActiveTerminal(devTerminals, state.terminalByScope[scope]),
    selectTerminal: (terminal) => dispatch({ type: "selectTerminal", scope, terminalId: terminal.id }),
  }), [value, devTerminals, state.terminalByScope, scope]);

  return (
    <PcTargetsContext.Provider value={targets}>
      <SelectionContext.Provider value={value}>
        <DevSelectionContext.Provider value={devValue}>
          <ArtifactsProvider projectId={activeProject?.id ?? null}>{children}</ArtifactsProvider>
        </DevSelectionContext.Provider>
      </SelectionContext.Provider>
    </PcTargetsContext.Provider>
  );
}

export function useSelection(dev = false): SelectionContextValue {
  const context = useContext(dev ? DevSelectionContext : SelectionContext);
  if (!context) throw new Error("useSelection must be used inside SelectionProvider");
  return context;
}
