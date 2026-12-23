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
        return previous && isOlder(terminal, previous) ? previous : terminal;
      });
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
      if (previous && (isOlder(action.terminal, previous) || sameTerminal(previous, action.terminal))) return state;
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
    a.state_version === b.state_version &&
    a.title === b.title &&
    a.status === b.status &&
    a.exit_code === b.exit_code &&
    a.controller === b.controller &&
    a.agent_command === b.agent_command &&
    a.sudo_prompt === b.sudo_prompt &&
    a.ssh_password_attempt === b.ssh_password_attempt &&
    a.cwd === b.cwd &&
    a.workspace_id === b.workspace_id &&
    a.artifact_id === b.artifact_id &&
    a.vm_id === b.vm_id &&
    a.command === b.command &&
    a.environment.id === b.environment.id &&
    a.environment.available === b.environment.available &&
    a.disk_allowlist_enabled === b.disk_allowlist_enabled &&
    a.require_disk_inventory === b.require_disk_inventory &&
    sameList(a.test_devices, b.test_devices) &&
    a.test_devices_version === b.test_devices_version
  );
}

function isOlder(incoming: Terminal, current: Terminal): boolean {
  return incoming.state_version != null && current.state_version != null &&
    incoming.state_version < current.state_version;
}

function sameList(a: readonly string[] | undefined, b: readonly string[] | undefined): boolean {
  const left = a ?? [];
  const right = b ?? [];
  return left.length === right.length && left.every((item, index) => item === right[index]);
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
