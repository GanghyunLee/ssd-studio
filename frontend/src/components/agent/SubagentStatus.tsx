import { isSubagentActive, type Subagent } from "@agent-loom/chat-ui";
import { ChevronRight, GitFork } from "lucide-react";
import { useState } from "react";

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

export function SubagentProgress({
  agents,
  onOpenTranscript,
}: {
  agents: readonly Subagent[];
  onOpenTranscript: OpenTranscript;
}) {
  // A chain starts with a single row. Keep its details visible when the group replaces it.
  const [firstOpen, setFirstOpen] = useState(false);
  const [first] = agents;
  if (!first) return null;
  if (agents.length === 1) {
    return <SubagentStatus agent={first} onOpenTranscript={onOpenTranscript} onToggle={setFirstOpen} />;
  }

  const completed = agents.filter((agent) => agent.status === "completed").length;
  const failed = agents.filter((agent) => agent.status === "failed").length;
  const stopped = agents.filter((agent) => agent.status === "stopped").length;
  const active = agents.filter(isSubagentActive).length;
  return (
    <details className="alc-tools ss-subagents" open={firstOpen}>
      <summary className="alc-tools-summary">
        <GitFork className="ss-subagents__icon" size={14} aria-hidden />
        <span className="alc-tools-text">
          <span className="alc-tools-title">맡기기 {agents.length}개</span>
          <span className="alc-tools-names">
            {" · 완료 "}{completed}
            {failed > 0 && ` · 실패 ${failed}`}
            {stopped > 0 && ` · 중단 ${stopped}`}
          </span>
        </span>
        {active > 0 && (
          <span className="alc-status alc-status--pending" role="img"
            aria-label={`진행 중 ${active}개`} title={`진행 중 ${active}개`}>
            <span className="alc-spinner" />
          </span>
        )}
        <ChevronRight className="alc-chevron" size={14} aria-hidden />
      </summary>
      <div className="alc-tools-body ss-subagents__members">
        {agents.map((agent) => (
          <SubagentStatus key={`${agent.source}:${agent.id}`} agent={agent}
            initiallyOpen={agent === first && firstOpen} onOpenTranscript={onOpenTranscript} />
        ))}
      </div>
    </details>
  );
}

function SubagentStatus({
  agent,
  onOpenTranscript,
  initiallyOpen,
  onToggle,
}: {
  agent: Subagent;
  onOpenTranscript: OpenTranscript;
  initiallyOpen?: boolean;
  onToggle?: (open: boolean) => void;
}) {
  const name = agent.label ?? agent.id.slice(0, 8);
  const model = agent.model?.trim();
  const instruction = agent.instruction?.trim() ? agent.instruction : null;
  const status = statusLabels[agent.status];
  const running = isSubagentActive(agent);
  const canOpen = agent.source === "delegation" || agent.source === "codex_delegation";
  return (
    <details className="alc-tools ss-subagents" open={initiallyOpen}>
      <summary className="alc-tools-summary"
        onClick={onToggle && ((event) => onToggle(!event.currentTarget.closest("details")!.open))}>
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
