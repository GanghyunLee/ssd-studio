import type { Artifact } from "../api";
import { useStudioEvents } from "./events";
import { useApi } from "./StudioContext";
import { useResource, type Resource } from "./useResource";

/**
 * Artifacts of one project (`null`: none, stays `loading` without data). Reloads on
 * `artifacts_changed` for that project and whenever the events socket (re)opens. Shared by the
 * "+" menu and settings › 실행 파일 (architecture.md §9.2).
 */
export function useArtifacts(projectId: string | null): Resource<Artifact[]> {
  const api = useApi();
  const artifacts = useResource(projectId === null ? null : `artifacts:${projectId}`, (signal) =>
    projectId === null ? Promise.resolve([]) : api.listArtifacts(projectId, signal),
  );
  const { reload } = artifacts;
  useStudioEvents(["artifacts_changed"], (event) => {
    if (projectId === null) return;
    // An event without a project id may concern any project.
    if (event && typeof event.project_id === "string" && event.project_id !== projectId) return;
    reload();
  });
  return artifacts;
}
