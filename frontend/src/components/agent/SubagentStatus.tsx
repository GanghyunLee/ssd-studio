import { isSubagentActive, type Subagent } from "@agent-loom/chat-ui";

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
  codex: "Codex",
  delegation: "로컬 위임",
};

export function SubagentStatus({
  subagents,
  onOpenTranscript,
}: {
  subagents: readonly Subagent[];
  onOpenTranscript: (id: string, label: string) => void;
}) {
  const activeCount = subagents.filter(isSubagentActive).length;
  return (
    <details className="ss-subagents">
      <summary>
        서브에이전트 {subagents.length}{activeCount > 0 && <span> · 진행 중 {activeCount}</span>}
      </summary>
      <ul className="ss-subagents__list">
        {subagents.slice().reverse().map((agent) => {
          const name = agent.label ?? agent.id.slice(0, 8);
          const status = statusLabels[agent.status];
          const canOpen = agent.source === "delegation" && !isSubagentActive(agent) && agent.status !== "unknown";
          return (
            <li key={`${agent.source}:${agent.id}`} className="ss-subagents__row">
              <div className="ss-subagents__name" title={agent.id}>
                {name} <span>{sourceLabels[agent.source]}</span>
              </div>
              <span className="ss-subagents__status" data-status={agent.status}>{status}</span>
              {canOpen && (
                <button
                  type="button"
                  className="ss-subagents__transcript"
                  aria-label={`${name} 실행 기록 열기`}
                  onClick={() => onOpenTranscript(agent.id, `${name} · ${status}`)}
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
