import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  ApiError, type ArtifactDeployInput, type ArtifactDeployResult, type ArtifactRunInput,
  type CreateTerminalInput, type Terminal, type TestDevicesInput,
} from "../api";
import { useStudioEvents } from "./events";
import { useApi } from "./StudioContext";
import { initialTerminalsState, terminalsReducer, type TerminalsState } from "./terminalsReducer";

interface TerminalsContextValue extends TerminalsState {
  reload: () => void;
  /** Applies a terminal snapshot from a terminal socket `state` frame. */
  applyState: (terminal: Terminal) => void;
  create: (input: CreateTerminalInput) => Promise<Terminal>;
  openVmConsole: (environmentId: string, vmId: string, workspaceId?: string, version?: string | null) => Promise<Terminal>;
  /** Runs an artifact in a new artifact terminal and lists it right away. */
  runArtifact: (projectId: string, artifactId: string, input: ArtifactRunInput) => Promise<Terminal>;
  rerunTerminalArtifact: (terminalId: string) => Promise<void>;
  deployArtifact: (projectId: string, artifactId: string, input: ArtifactDeployInput) => Promise<ArtifactDeployResult>;
  rename: (terminalId: string, title: string) => Promise<void>;
  close: (terminalId: string) => Promise<void>;
  takeover: (terminalId: string, interrupt: boolean) => Promise<void>;
  /**
   * Replaces the list edited from `version`. On 409 `test_devices_changed` it refetches the
   * terminals (so the stale list is not shown) and rethrows.
   */
  setTestDevices: (terminalId: string, input: TestDevicesInput) => Promise<void>;
}

const TerminalsContext = createContext<TerminalsContextValue | null>(null);

/** All terminal sessions of the server (filtered per workspace by the views). */
export function TerminalsProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const [state, dispatch] = useReducer(terminalsReducer, initialTerminalsState);
  const [generation, setGeneration] = useState(0);
  const latestRequest = useRef(0);

  useEffect(() => {
    const requestId = ++latestRequest.current;
    const controller = new AbortController();
    api.listTerminals({ signal: controller.signal }).then(
      (terminals) => {
        if (requestId === latestRequest.current) dispatch({ type: "loaded", terminals });
      },
      (error: unknown) => {
        if (!controller.signal.aborted && requestId === latestRequest.current) {
          dispatch({ type: "failed", error });
        }
      },
    );
    return () => controller.abort();
  }, [api, generation]);

  const reload = useCallback(() => setGeneration((value) => value + 1), []);
  // `test_devices_cleared` comes with `terminals_changed`; refetching on it too keeps the list
  // right even if only one of the two arrives.
  useStudioEvents(["terminals_changed", "test_devices_cleared"], reload);

  const applyState = useCallback((terminal: Terminal) => {
    dispatch({ type: "upserted", terminal });
    return terminal;
  }, []);

  const value = useMemo<TerminalsContextValue>(
    () => ({
      ...state,
      reload,
      applyState,
      create: async (input) => applyState(await api.createTerminal(input)),
      openVmConsole: async (environmentId, vmId, workspaceId, version) =>
        applyState(await api.openVmConsole(environmentId, vmId, workspaceId, version)),
      runArtifact: async (projectId, artifactId, input) => applyState(await api.runArtifact(projectId, artifactId, input)),
      rerunTerminalArtifact: async (terminalId) => {
        applyState(await api.rerunTerminalArtifact(terminalId));
        reload();
      },
      deployArtifact: async (projectId, artifactId, input) => {
        const result = await api.deployArtifact(projectId, artifactId, input);
        if (result.terminal) applyState(result.terminal);
        return result;
      },
      rename: async (terminalId, title) => {
        applyState(await api.renameTerminal(terminalId, title));
      },
      close: async (terminalId) => {
        await api.closeTerminal(terminalId);
        dispatch({ type: "removed", terminalId });
      },
      takeover: async (terminalId, interrupt) => {
        applyState(await api.takeoverTerminal(terminalId, { interrupt }));
      },
      setTestDevices: async (terminalId, input) => {
        try {
          applyState(await api.setTerminalTestDevices(terminalId, input));
        } catch (error) {
          if (isTestDevicesChanged(error)) reload();
          throw error;
        }
      },
    }),
    [api, state, reload, applyState],
  );

  return <TerminalsContext.Provider value={value}>{children}</TerminalsContext.Provider>;
}

/** The designation PUT was made from a stale list (409 `test_devices_changed`). */
export function isTestDevicesChanged(error: unknown): boolean {
  return error instanceof ApiError && error.code === "test_devices_changed";
}

/** The terminal was opened before its SSH host's connection settings changed (409 `environment_changed`). */
export function isEnvironmentChanged(error: unknown): boolean {
  return error instanceof ApiError && error.code === "environment_changed";
}

export function useTerminals(): TerminalsContextValue {
  const context = useContext(TerminalsContext);
  if (!context) throw new Error("useTerminals must be used inside TerminalsProvider");
  return context;
}
