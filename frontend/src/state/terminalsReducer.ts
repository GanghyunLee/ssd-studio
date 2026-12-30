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
    case "loaded": {
      const existing = new Map(state.terminals.map((terminal) => [terminal.id, terminal]));
      const terminals = action.terminals.map((terminal) => {
        const previous = existing.get(terminal.id);
        return reconcile(previous, terminal);
      });
      if (state.status === "ready" && state.error === null && terminals.length === state.terminals.length &&
          terminals.every((terminal, index) => terminal === state.terminals[index])) return state;
      return { status: "ready", terminals, error: null };
    }
    case "failed":
      // Keep showing the last known list; only a first load failure is an error state.
      return state.status === "loading"
        ? { ...state, status: "error", error: action.error }
        : { ...state, error: action.error };
    case "upserted": {
      const index = state.terminals.findIndex((terminal) => terminal.id === action.terminal.id);
      if (index === -1) return { ...state, terminals: [...state.terminals, action.terminal] };
      const previous = state.terminals[index];
      if (reconcile(previous, action.terminal) === previous) return state;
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

function reconcile(previous: Terminal | undefined, incoming: Terminal): Terminal {
  if (!previous) return incoming;
  if (incoming.state_version != null && previous.state_version != null &&
      incoming.state_version < previous.state_version) return previous;
  return incoming.state_version === previous.state_version && sameSnapshot(previous, incoming) ? previous : incoming;
}

// REST and socket snapshots are plain JSON. Include nested environment, command and deployment
// fields even when the terminal session version has not changed.
function sameSnapshot(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object" || Array.isArray(a) !== Array.isArray(b)) return false;
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length &&
    keys.every((key) => Object.hasOwn(b, key) && sameSnapshot(Reflect.get(a, key), Reflect.get(b, key)));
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
