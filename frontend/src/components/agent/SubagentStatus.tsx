import { isSubagentActive, type Subagent } from "@agent-loom/chat-ui";
import { ChevronRight, GitFork } from "lucide-react";

const statusLabels: Record<Subagent["status"], string> = {
  pending: "시작 대기",
  running: "실행 중",
  paused: "일시 정지",
  completed: "완료",
  failed: "실패",
  stopped: "중단됨",
  unknown: "상태 미확인",
};

const sourceLabels: Record<Subagent["source"], string> = {
  claude: "Claude",
  codex: "Codex 네이티브",
  delegation: "로컬 위임",
  codex_delegation: "Studio Codex",
};

export function SubagentStatus({
  subagents,
  onOpenTranscript,
}: {
  subagents: readonly Subagent[];
  onOpenTranscript: (id: string, label: string, running: boolean) => void;
}) {
  const visibleAgents = subagents.filter(({ status }) => status !== "failed" && status !== "stopped");
  if (visibleAgents.length === 0) return null;

  const activeCount = visibleAgents.filter(isSubagentActive).length;
  const completedCount = visibleAgents.filter(({ status }) => status === "completed").length;
  const unknownCount = visibleAgents.length - activeCount - completedCount;
  return (
    <details className="alc-tools ss-subagents">
      <summary className="alc-tools-summary">
        <GitFork className="alc-tools-icon" size={14} aria-hidden />
        <span className="alc-tools-text">
          <span className="alc-tools-title">맡기기 {visibleAgents.length}개</span>
          {activeCount > 0 && <span className="alc-tools-names"> · 진행 중 {activeCount}</span>}
          {completedCount > 0 && <span className="alc-tools-names"> · 완료 {completedCount}</span>}
          {unknownCount > 0 && <span className="alc-tools-names"> · 상태 미확인 {unknownCount}</span>}
        </span>
        {activeCount > 0 && <span className="alc-spinner" aria-hidden="true" />}
        <ChevronRight className="alc-chevron" size={14} aria-hidden />
      </summary>
      <ul className="alc-tools-body ss-subagents__list">
        {visibleAgents.reverse().map((agent) => {
          const name = agent.label ?? agent.id.slice(0, 8);
          const status = statusLabels[agent.status];
          const running = isSubagentActive(agent);
          const canOpen = agent.source === "delegation" || agent.source === "codex_delegation";
          return (
            <li key={`${agent.source}:${agent.id}`} className="alc-tool ss-subagents__row">
              <div className="ss-subagents__name" title={agent.id}>
                {name} <span>{sourceLabels[agent.source]}</span>
              </div>
              <span className="ss-subagents__status" data-status={agent.status}>{status}</span>
              {canOpen && (
                <button
                  type="button"
                  className="alc-tool-action"
                  aria-label={`${name} 실행 기록 열기`}
                  onClick={() => onOpenTranscript(agent.id, running ? name : `${name} · ${status}`, running)}
                >
                  기록 열기
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </details>
  );
}
