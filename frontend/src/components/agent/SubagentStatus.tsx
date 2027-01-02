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

type OpenTranscript = (id: string, label: string, running: boolean) => void;

export function SubagentStatus({
  agent,
  onOpenTranscript,
}: {
  agent: Subagent;
  onOpenTranscript: OpenTranscript;
}) {
  const name = agent.label ?? agent.id.slice(0, 8);
  const model = agent.model?.trim();
  const instruction = agent.instruction?.trim() ? agent.instruction : null;
  const status = statusLabels[agent.status];
  const running = isSubagentActive(agent);
  const canOpen = agent.source === "delegation" || agent.source === "codex_delegation";
  return (
    <details className="alc-tools ss-subagents">
      <summary className="alc-tools-summary">
        <GitFork className="ss-subagents__icon" size={14} aria-hidden />
        <span className="alc-tools-text" title={name}>
          <span className="alc-tools-title">맡기기</span>
          <span className="alc-tools-names"> · {name}</span>
        </span>
        {agent.status === "running" || agent.status === "completed" ? (
          <span className={running ? "alc-status alc-status--pending" : "alc-status alc-status--success"}
            role="img" aria-label={status} title={status}>
            {running && <span className="alc-spinner" />}
          </span>
        ) : (
          <>
            <span className="ss-subagents__status" data-status={agent.status}>{status}</span>
            {running && <span className="alc-spinner" aria-hidden="true" />}
          </>
        )}
        <ChevronRight className="alc-chevron" size={14} aria-hidden />
      </summary>
      <div className="alc-tools-body">
        <div className="ss-subagents__row">
          <div className="ss-subagents__name" title={agent.id}>
            {!instruction && `${name} `}
            <span>{sourceLabels[agent.source]}</span>
            {model && <> · <span>{model}</span></>}
          </div>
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
        </div>
        {instruction && <div className="ss-subagents__instruction">{instruction}</div>}
      </div>
    </details>
  );
}
