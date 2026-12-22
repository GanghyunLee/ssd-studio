import { Bot, CircleCheck, Hand } from "lucide-react";
import { useEffect, useState } from "react";
import type { Terminal } from "../../api";
import { Button } from "../ui/Button";

/** How long the slot stays open after the agent lets go, so back-to-back commands do not flicker. */
export const AGENT_BANNER_LINGER_MS = 900;

/** `value`, held true for `ms` after it turns false (restarted on every true → false edge). */
function useLingering(value: boolean, ms: number): boolean {
  const [previous, setPrevious] = useState(value);
  const [lingering, setLingering] = useState(false);
  const [edge, setEdge] = useState(0);
  if (previous !== value) {
    setPrevious(value);
    if (!value) {
      setLingering(true);
      setEdge((count) => count + 1);
    }
  }
  useEffect(() => {
    if (!lingering) return undefined;
    const timer = setTimeout(() => setLingering(false), ms);
    return () => clearTimeout(timer);
  }, [lingering, edge, ms]);
  return value || lingering;
}

export interface AgentBannerSlotProps {
  terminal: Terminal;
  /** Only the shown terminal renders the banner; hidden ones just keep the space. */
  shown: boolean;
  onTakeover: (interrupt: boolean) => Promise<void>;
}

/**
 * Space above a terminal for the agent banner. It takes part in the layout (the xterm below is
 * refitted to the remaining height) instead of floating over the first rows. It opens when the
 * agent takes control and closes a little after it lets go, showing that control came back.
 * The slot is reserved for hidden agent terminals too, so switching tabs does not resize them.
 */
export function AgentBannerSlot({ terminal, shown, onTakeover }: AgentBannerSlotProps) {
  const agent = terminal.controller === "agent";
  const open = useLingering(agent, AGENT_BANNER_LINGER_MS) || terminal.sudo_prompt;
  return (
    <div className="ss-agent-slot" data-open={open || undefined}>
      {shown && open && (terminal.sudo_prompt ? (
        <div className="ss-agent-banner" role="alert" aria-label="sudo 인증 확인 필요">
          <Hand size={14} aria-hidden className="ss-agent-banner__icon" />
          <span className="ss-agent-banner__text" title={terminal.environment.detail ?? terminal.environment.label}>
            sudo 인증 요청 감지 · 호스트와 명령을 확인한 뒤 이 터미널에만 직접 입력하세요. 취소는 Ctrl+C
          </span>
        </div>
      ) : agent ? <AgentControlBanner terminal={terminal} onTakeover={onTakeover} /> : <ControlReturned />)}
    </div>
  );
}

function ControlReturned() {
  return (
    <div className="ss-agent-banner" data-done role="status" aria-label="제어권 돌아옴">
      <CircleCheck size={14} aria-hidden className="ss-agent-banner__icon" />
      <span className="ss-agent-banner__text">터미널 제어권이 사용자에게 돌아왔습니다</span>
    </div>
  );
}

export interface AgentControlBannerProps {
  terminal: Terminal;
  onTakeover: (interrupt: boolean) => Promise<void>;
}

/**
 * Shown above a terminal while the agent runs a command in it (architecture.md §5.1). User
 * keystrokes are rejected by the server until the user takes over.
 */
export function AgentControlBanner({ terminal, onTakeover }: AgentControlBannerProps) {
  const [busy, setBusy] = useState<"takeover" | "interrupt" | null>(null);

  async function takeover(interrupt: boolean) {
    setBusy(interrupt ? "interrupt" : "takeover");
    try {
      await onTakeover(interrupt);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="ss-agent-banner" role="status" aria-label="에이전트 실행 중">
      <span className="ss-agent-banner__pulse" aria-hidden />
      <Bot size={14} aria-hidden className="ss-agent-banner__icon" />
      <span className="ss-agent-banner__text">
        에이전트 실행 중
        {terminal.agent_command && (
          <>
            :{" "}
            <code className="ss-agent-banner__command" title={terminal.agent_command}>
              {terminal.agent_command}
            </code>
          </>
        )}
      </span>
      <Button
        size="sm"
        variant="ghost"
        className="ss-agent-banner__secondary"
        busy={busy === "interrupt"}
        disabled={busy !== null}
        onClick={() => void takeover(true)}
        title="실행 중인 명령에 Ctrl+C를 보내고 제어권을 가져옵니다"
      >
        중단하고 가져오기
      </Button>
      <Button
        size="sm"
        variant="primary"
        icon={<Hand size={12} aria-hidden />}
        busy={busy === "takeover"}
        disabled={busy !== null}
        onClick={() => void takeover(false)}
        title="명령은 계속 실행되고, 이후 입력은 사용자가 합니다. 에이전트의 실행은 user_takeover로 끝납니다."
      >
        제어권 가져오기
      </Button>
    </div>
  );
}
