import type { Workspace } from "../../api";
import { basename } from "../paths";

/** Branch name, detached HEAD, or "루트" for a non-git root. */
export function workspaceLabel(workspace: Workspace): string {
  if (workspace.branch) return workspace.branch;
  if (workspace.head) return `HEAD ${workspace.head.slice(0, 7)}`;
  return workspace.kind === "root" ? "루트" : basename(workspace.path);
}
