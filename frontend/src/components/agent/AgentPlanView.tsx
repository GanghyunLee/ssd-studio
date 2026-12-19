import { Markdown, type PlanViewTarget } from "@agent-loom/chat-ui";
import { X } from "lucide-react";
import { useLayoutEffect, useRef } from "react";
import { Button } from "../ui/Button";

export interface PlanViewHost {
  container: HTMLDivElement;
  focusAgentToggle: () => void;
}

export interface OpenPlan {
  target: PlanViewTarget;
  opener: HTMLButtonElement;
  sidebar: HTMLElement | null;
}

export interface PlanPreview {
  opened: OpenPlan;
  status: PlanViewTarget["status"];
}

const statusLabels: Record<PlanViewTarget["status"], string> = {
  pending: "대기 중",
  sending: "응답 보내는 중",
  send_failed: "전송 실패",
  invalid: "응답 확인 필요",
  answered: "답변 완료",
  declined: "건너뜀",
  approved: "승인됨",
  rejected: "수정 요청됨",
  withdrawn: "요청 철회됨",
  closed: "요청 종료됨",
  success: "호출 완료",
  error: "호출 실패",
  interrupted: "호출 중단됨",
};

export function isPlanWaiting({ opened, status }: PlanPreview): boolean {
  return opened.target.requestId !== undefined && (
    status === "pending" || status === "sending" || status === "send_failed" || status === "invalid"
  );
}

export function AgentPlanView({ preview, hidden, theme, onClose }: {
  preview: PlanPreview;
  hidden: boolean;
  theme: "dark" | "light";
  onClose: () => void;
}) {
  const { opened, status } = preview;
  const { markdown, title } = opened.target;
  const heading = useRef<HTMLHeadingElement>(null);
  const body = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    if (body.current) body.current.scrollTop = 0;
    heading.current?.focus({ preventScroll: true });
  }, [opened]);

  return (
    <section
      className="ss-plan-view"
      aria-label="계획 크게 보기"
      hidden={hidden}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || event.defaultPrevented) return;
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }}
    >
      <header className="ss-plan-view__header">
        <h2 ref={heading} tabIndex={-1}>{title}</h2>
        <p role="status" className="ss-plan-view__status">{statusLabels[status]}</p>
        <Button size="sm" variant="ghost" icon={<X size={15} aria-hidden />} onClick={onClose}>
          닫기
        </Button>
      </header>
      {isPlanWaiting(preview) && (
        <p className="ss-plan-view__hint">승인·피드백은 오른쪽 에이전트 패널에서</p>
      )}
      <div ref={body} className="ss-plan-view__body alc-theme" data-theme={theme} role="region" aria-label="계획 본문" tabIndex={0}>
        <Markdown source={markdown} />
      </div>
    </section>
  );
}
