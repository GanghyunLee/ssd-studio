import type { ToolCallAction, ToolCallActionTarget } from "@agent-loom/chat-ui";
import { Pin } from "lucide-react";
import { useCallback, useState, type ReactNode } from "react";
import { useBootstrap } from "../../state/catalog";
import { useProjects } from "../../state/projects";
import { ArtifactEditor, type ArtifactPrefill } from "../artifacts/ArtifactEditor";
import { pinPrefill } from "./pinCommand";

export interface PinCommand {
  /**
   * For chat-ui `ChatPanel`'s `getToolCallActions`. Called any number of times while rendering, so
   * pure and cheap (`pinPrefill` only); its identity changes only with what it reads.
   */
  getToolCallActions: (call: ToolCallActionTarget) => readonly ToolCallAction[] | undefined;
  /** The "에이전트 명령 고정" dialog while open; render it next to the chat. */
  dialog: ReactNode;
}

/**
 * "고정" buttons on agent command calls and the dialog they open (architecture.md §9.4). The
 * artifact is registered in `projectId`, the chat workspace's project, only when the user saves.
 */
export function usePinCommand(projectId: string): PinCommand {
  const { claude_shell_environments: shellEnvironments } = useBootstrap();
  const { projects } = useProjects();
  const [prefill, setPrefill] = useState<Extract<ArtifactPrefill, { kind: "command" }> | null>(null);

  const getToolCallActions = useCallback(
    (call: ToolCallActionTarget): readonly ToolCallAction[] | undefined => {
      const values = pinPrefill(call, shellEnvironments);
      if (!values) return undefined;
      return [
        {
          id: "ssd-studio.pin",
          label: "고정",
          title: "이 명령을 실행 파일로 등록",
          icon: <Pin size={13} aria-hidden />,
          onSelect: () => setPrefill(values),
        },
      ];
    },
    // Everything it reads: `setPrefill` is stable.
    [shellEnvironments],
  );

  const projectName = projects.data?.find((project) => project.id === projectId)?.name ?? projectId;
  const dialog = prefill ? (
    <ArtifactEditor
      // A new pin starts a fresh form.
      key={`${prefill.environmentId}\n${prefill.command}`}
      projectId={projectId}
      projectName={projectName}
      artifact={null}
      prefill={prefill}
      onClose={() => setPrefill(null)}
    />
  ) : null;

  return { getToolCallActions, dialog };
}
