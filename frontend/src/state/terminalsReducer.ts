import type { Terminal } from "../api";

export interface TerminalsState {
  status: "loading" | "ready" | "error";
  terminals: Terminal[];
  error: unknown;
}

export type TerminalsAction =
  | { type: "loaded"; terminals: Terminal[] }
  | { type: "failed"; error: unknown }
  /** A single terminal from a create/rename response or a terminal socket `state` frame. */
  | { type: "upserted"; terminal: Terminal }
  | { type: "removed"; terminalId: string };

export const initialTerminalsState: TerminalsState = { status: "loading", terminals: [], error: null };

export function terminalsReducer(state: TerminalsState, action: TerminalsAction): TerminalsState {
  switch (action.type) {
    case "loaded":
      return { status: "ready", terminals: action.terminals, error: null };
    case "failed":
      // Keep showing the last known list; only a first load failure is an error state.
      return state.status === "loading"
        ? { ...state, status: "error", error: action.error }
        : { ...state, error: action.error };
    case "upserted": {
      const index = state.terminals.findIndex((terminal) => terminal.id === action.terminal.id);
      if (index === -1) return { ...state, terminals: [...state.terminals, action.terminal] };
      if (sameTerminal(state.terminals[index], action.terminal)) return state;
      const terminals = state.terminals.slice();
      terminals[index] = action.terminal;
      return { ...state, terminals };
    }
    case "removed": {
      const terminals = state.terminals.filter((terminal) => terminal.id !== action.terminalId);
      return terminals.length === state.terminals.length ? state : { ...state, terminals };
    }
  }
}

function sameTerminal(a: Terminal | undefined, b: Terminal): boolean {
  return (
    a !== undefined &&
    a.title === b.title &&
    a.status === b.status &&
    a.exit_code === b.exit_code &&
    a.controller === b.controller &&
    a.agent_command === b.agent_command &&
    a.cwd === b.cwd &&
    a.workspace_id === b.workspace_id &&
    a.environment.id === b.environment.id &&
    a.environment.available === b.environment.available
  );
}

/**
 * Terminals shown for a workspace: its own sessions plus sessions without a workspace. When
 * `knownWorkspaceIds` is given (every workspace list has loaded), sessions whose workspace no
 * longer exists (removed worktree, unregistered project) count as unattached so they stay
 * reachable instead of running invisibly.
 */
export function terminalsForWorkspace(
  terminals: Terminal[],
  workspaceId: string | null,
  knownWorkspaceIds: ReadonlySet<string> | null = null,
): Terminal[] {
  return terminals.filter(
    // `== null`: the field may also be omitted.
    (terminal) =>
      terminal.workspace_id == null ||
      terminal.workspace_id === workspaceId ||
      (knownWorkspaceIds !== null && !knownWorkspaceIds.has(terminal.workspace_id)),
  );
}
