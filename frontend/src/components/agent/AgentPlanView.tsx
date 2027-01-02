import { Markdown, type PlanViewTarget } from "@agent-loom/chat-ui";
import { X } from "lucide-react";
import { useLayoutEffect, useRef, type Ref } from "react";
import { Button } from "../ui/Button";

export interface PlanViewHost {
  container: HTMLDivElement;
  covered?: boolean;
  reveal?: () => void;
  focusAgentToggle: () => void;
}

export interface PlanViewState {
  target: PlanViewTarget;
  openedBy: { button: HTMLButtonElement } | null;
}

const statusLabels: Record<PlanViewTarget["status"], string> = {
  pending: "대기 중",
  sending: "응답 보내는 중",
  send_failed: "전송 실패",
  invalid: "응답 확인 필요",
  answered: "답변 완료",
  declined: "건너뜀",
  approved: "승인됨",
  rejected: "계속 계획 요청됨",
  withdrawn: "요청 철회됨",
  closed: "요청 종료됨",
  success: "호출 완료",
  error: "호출 실패",
  interrupted: "호출 중단됨",
};

function isPlanWaiting({ source, status }: PlanViewTarget): boolean {
  return source === "request" && (
    status === "pending" || status === "sending" || status === "send_failed" || status === "invalid"
  );
}

export function AgentPlanView({ ref, preview, hidden, theme, onClose }: {
  ref: Ref<HTMLElement>;
  preview: PlanViewState;
  hidden: boolean;
  theme: "dark" | "light";
  onClose: () => void;
}) {
  const { target, openedBy } = preview;
  const { markdown, title, status } = target;
  const requestId = target.source === "request" ? target.requestId : null;
  const feedback = target.source !== "call" && status === "rejected" ? target.feedback : null;
  const statusLabel = target.source === "call" && status === "pending" ? "호출 진행 중" : statusLabels[status];
  const heading = useRef<HTMLHeadingElement>(null);
  const body = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    if (body.current) body.current.scrollTop = 0;
  }, [openedBy, markdown, requestId]);

  useLayoutEffect(() => {
    if (openedBy) heading.current?.focus({ preventScroll: true });
  }, [openedBy]);

  return (
    <section
      ref={ref}
      className="ss-plan-view"
      aria-label="계획 크게 보기"
      hidden={hidden}
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || event.defaultPrevented || event.nativeEvent.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }}
    >
      <header className="ss-plan-view__header">
        <h2 ref={heading} tabIndex={-1}>{title}</h2>
        <p role="status" className="ss-plan-view__status">{statusLabel}</p>
        <Button size="sm" variant="ghost" icon={<X size={15} aria-hidden />} onClick={onClose}>
          닫기
        </Button>
      </header>
      {isPlanWaiting(target) && (
        <p className="ss-plan-view__hint">승인과 피드백은 에이전트 패널에서 보내세요.</p>
      )}
      <div ref={body} className="ss-plan-view__body alc-theme" data-theme={theme} role="region" aria-label="계획 본문" tabIndex={0}>
        <Markdown source={markdown} />
        {feedback && (
          <div className="ss-plan-view__feedback">
            <strong>피드백</strong>
            <p>{feedback}</p>
          </div>
        )}
      </div>
    </section>
  );
}
