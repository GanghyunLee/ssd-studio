import type { Terminal } from "../api";
import { isRecord, parseStringRecord } from "./storage";

/** What the user is looking at. Persisted, so a reload returns to the same place. */
export interface SelectionState {
  projectId: string | null;
  workspaceId: string | null;
  /** Set only by automatic cleanup. Never restored from storage. */
  clearedWorkspace?: { projectId: string; workspaceId: string } | null;
  /** Last active terminal per workspace scope (see `terminalScope`). */
  terminalByScope: Record<string, string>;
  collapsedProjects: string[];
}

export type SelectionAction =
  | { type: "selectWorkspace"; projectId: string; workspaceId: string }
  | { type: "clearWorkspace"; projectId: string; workspaceId: string }
  | { type: "selectTerminal"; scope: string; terminalId: string }
  | { type: "toggleProject"; projectId: string }
  | { type: "expandProject"; projectId: string }
  /** The project was unregistered (or vanished): drop everything that refers to it. */
  | { type: "forgetProject"; projectId: string };

export const initialSelection: SelectionState = {
  projectId: null,
  workspaceId: null,
  terminalByScope: {},
  collapsedProjects: [],
};

/** Scope key of the terminal tab strip: the workspace id, or `""` without a workspace. */
export function terminalScope(workspaceId: string | null): string {
  return workspaceId ?? "";
}

export function selectionReducer(state: SelectionState, action: SelectionAction): SelectionState {
  switch (action.type) {
    case "selectWorkspace":
      if (state.projectId === action.projectId && state.workspaceId === action.workspaceId) return state;
      return { ...state, projectId: action.projectId, workspaceId: action.workspaceId, clearedWorkspace: null };
    case "clearWorkspace":
      if (state.projectId !== action.projectId || state.workspaceId !== action.workspaceId) return state;
      return { ...state, projectId: null, workspaceId: null,
        clearedWorkspace: { projectId: action.projectId, workspaceId: action.workspaceId } };
    case "selectTerminal":
      if (state.terminalByScope[action.scope] === action.terminalId) return state;
      return {
        ...state,
        terminalByScope: { ...state.terminalByScope, [action.scope]: action.terminalId },
      };
    case "toggleProject": {
      const collapsed = state.collapsedProjects.includes(action.projectId);
      return {
        ...state,
        collapsedProjects: collapsed
          ? state.collapsedProjects.filter((id) => id !== action.projectId)
          : [...state.collapsedProjects, action.projectId],
      };
    }
    case "expandProject":
      if (!state.collapsedProjects.includes(action.projectId)) return state;
      return {
        ...state,
        collapsedProjects: state.collapsedProjects.filter((id) => id !== action.projectId),
      };
    case "forgetProject": {
      const active = state.projectId === action.projectId;
      return {
        ...state,
        projectId: active ? null : state.projectId,
        workspaceId: active ? null : state.workspaceId,
        collapsedProjects: state.collapsedProjects.filter((id) => id !== action.projectId),
      };
    }
  }
}

/** The remembered terminal when it is still listed, else the first one. */
export function pickActiveTerminal(visible: Terminal[], remembered: string | undefined): Terminal | null {
  return visible.find((terminal) => terminal.id === remembered) ?? visible[0] ?? null;
}

export function parseSelection(value: unknown): SelectionState | null {
  if (!isRecord(value)) return null;
  const projectId = typeof value.projectId === "string" ? value.projectId : null;
  const workspaceId = typeof value.workspaceId === "string" ? value.workspaceId : null;
  return {
    projectId: projectId && workspaceId ? projectId : null,
    workspaceId: projectId && workspaceId ? workspaceId : null,
    terminalByScope: parseStringRecord(value.terminalByScope) ?? {},
    collapsedProjects: Array.isArray(value.collapsedProjects)
      ? value.collapsedProjects.filter((id): id is string => typeof id === "string")
      : [],
  };
}
