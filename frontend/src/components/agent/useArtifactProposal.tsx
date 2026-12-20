import type { AgentEvent, ToolCallActionTarget } from "@agent-loom/chat-ui";
import { useCallback, useState } from "react";
import { useEnvironments } from "../../state/catalog";
import { useProjects } from "../../state/projects";
import { ArtifactEditor, type ArtifactPrefill } from "../artifacts/ArtifactEditor";
import { Button } from "../ui/Button";

interface Proposal {
  callId: string;
  sessionId: string;
  prefill: Extract<ArtifactPrefill, { kind: "program" }>;
}

function readProposal(tool: string, result: string | null): Proposal["prefill"] | null {
  if ((tool !== "artifact_propose" && tool !== "mcp__host__artifact_propose") || !result) return null;
  try {
    const data = JSON.parse(result) as Record<string, unknown> | null;
    if (
      data?.kind !== "artifact_proposal" || typeof data.name !== "string" || !data.name.trim()
      || typeof data.path !== "string" || !data.path.trim()
      || typeof data.environment_id !== "string" || !data.environment_id.trim()
      || (data.cwd !== null && typeof data.cwd !== "string")
    ) return null;
    return {
      kind: "program",
      name: data.name,
      path: data.path,
      environmentId: data.environment_id,
      cwd: data.cwd ?? "",
    };
  } catch {
    return null;
  }
}

function sameTarget(first: Proposal["prefill"], second: Proposal["prefill"]): boolean {
  return first.path === second.path && first.environmentId === second.environmentId && first.cwd === second.cwd;
}

export function useArtifactProposal(projectId: string, sessionId: string | undefined) {
  const { projects } = useProjects();
  const environments = useEnvironments();
  const [queue, setQueue] = useState<Proposal[]>([]);
  const [review, setReview] = useState<Proposal | null>(null);

  const onToolCompleted = useCallback(
    (event: Extract<AgentEvent, { type: "tool_call_completed" }>, runSessionId: string | null) => {
      if (!runSessionId || event.is_error) return;
      const prefill = readProposal(event.tool_name, event.content);
      if (!prefill) return;
      setQueue((current) => {
        const proposals = current.filter((proposal) => proposal.sessionId === runSessionId);
        if (proposals.some((proposal) => sameTarget(proposal.prefill, prefill))) return current;
        return [...proposals, { callId: event.call_id, sessionId: runSessionId, prefill }];
      });
    },
    [],
  );

  const actionFor = useCallback((call: ToolCallActionTarget) => {
    if (!call.sessionId || call.status !== "success") return undefined;
    const prefill = readProposal(call.toolName, call.result);
    if (!prefill) return undefined;
    const proposal = { callId: call.callId, sessionId: call.sessionId, prefill };
    return [{ id: "ssd-studio.artifact-proposal", label: "실행 파일 등록 확인", onSelect: () => setReview(proposal) }];
  }, []);

  function dismiss(proposal: Proposal) {
    setQueue((current) => current.filter((item) =>
      item.sessionId !== proposal.sessionId || !sameTarget(item.prefill, proposal.prefill),
    ));
  }

  const proposals = queue.filter((proposal) => proposal.sessionId === sessionId);
  const cards = proposals.length > 0 && (
    <section aria-label="실행 파일 등록 제안" className="ss-agent__artifact-proposals">
      {proposals.map((proposal) => {
        const { name, path, environmentId } = proposal.prefill;
        const environment = environments.data?.find((item) => item.id === environmentId);
        return (
          <article key={proposal.callId} className="ss-agent__artifact-proposal" aria-label={name}>
            <p><strong>{name}</strong> <span>{environment?.label ?? environmentId}</span></p>
            <code>{path}</code>
            <div className="ss-agent__artifact-actions">
              <Button size="sm" onClick={() => setReview(proposal)}>확인하고 등록</Button>
              <Button size="sm" variant="ghost" onClick={() => dismiss(proposal)}>나중에</Button>
            </div>
          </article>
        );
      })}
    </section>
  );

  const dialog = review && review.sessionId === sessionId && (
    <ArtifactEditor
      key={review.callId}
      projectId={projectId}
      projectName={projects.data?.find((project) => project.id === projectId)?.name ?? projectId}
      artifact={null}
      prefill={review.prefill}
      onSaved={() => dismiss(review)}
      onClose={() => setReview(null)}
    />
  );

  return { onToolCompleted, actionFor, cards, dialog };
}
