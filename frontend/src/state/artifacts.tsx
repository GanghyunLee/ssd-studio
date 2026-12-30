import { createContext, useContext, type ReactNode } from "react";
import type { Artifact } from "../api";
import { useStudioEvents } from "./events";
import { useApi } from "./StudioContext";
import { useResource, type Resource } from "./useResource";

const ArtifactsContext = createContext<Resource<Artifact[]> | null>(null);

export function ArtifactsProvider({ projectId, children }: { projectId: string | null; children: ReactNode }) {
  const api = useApi();
  const artifacts = useResource(projectId === null ? null : `artifacts:${projectId}`, (signal) =>
    projectId === null ? Promise.resolve([]) : api.listArtifacts(projectId, signal),
    { reloadMode: "loading" },
  );
  const { reload } = artifacts;
  useStudioEvents(["artifacts_changed"], (event) => {
    if (projectId === null) return;
    // An event without a project id may concern any project.
    if (event && typeof event.project_id === "string" && event.project_id !== projectId) return;
    reload();
  });
  return <ArtifactsContext.Provider value={artifacts}>{children}</ArtifactsContext.Provider>;
}

export function useArtifacts() {
  const artifacts = useContext(ArtifactsContext);
  if (!artifacts) throw new Error("useArtifacts must be used inside ArtifactsProvider");
  return artifacts;
}
