import { ChatChip } from "@agent-loom/chat-ui";
import { Users } from "lucide-react";
import { useState } from "react";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import "./TeamMenu.css";

const teamPrefix = /^\s*@team(?:\s+|$)/;

export function isTeamRequest(content: string) {
  return teamPrefix.test(content);
}

const workflows = [
  { label: "병렬 조사", readOnly: true,
    prompt: "조사 담당자들이 독립적으로 나눠 조사하고, 근거와 결과를 종합해 주세요. 파일은 변경하지 마세요." },
  { label: "조사 → 계획", readOnly: true,
    prompt: "조사 담당의 결과를 계획 담당에게 전달해 변경 범위와 검증 방법을 제안해 주세요. 계획까지만 작성해 주세요." },
  { label: "조사 → 계획 → 구현", readOnly: false,
    prompt: "조사 담당의 결과를 계획 담당에게 전달하고, 계획에 따라 구현하고 검증해 주세요." },
  { label: "구현 → 독립 리뷰 → 수정", readOnly: false,
    prompt: "구현한 뒤 독립 리뷰 담당에게 변경분과 호출부를 검토하게 하고, 지적 사항을 반영해 다시 검증해 주세요." },
];

export function TeamMenu({ planOnly, disabled, draft }: {
  planOnly: boolean;
  disabled: boolean;
  draft: { value: string; onChange: (value: string) => void };
}) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState(false);

  function select(prompt: string) {
    const request = draft.value.replace(teamPrefix, "");
    const previous = workflows.find((item) => request.startsWith(item.prompt + "\n\n"));
    const task = previous ? request.slice(previous.prompt.length + 2) : request;
    const next = `@team ${prompt}\n\n${task}`;
    if (Array.from(next).length > 32_000) {
      setError(true);
      return;
    }
    draft.onChange(next);
    setOpen(false);
  }

  return <>
    <ChatChip icon={<Users size={14} />} disabled={disabled} onClick={() => {
      setError(false);
      setOpen(true);
    }}>팀</ChatChip>
    {open && !disabled && <Dialog title="팀 작업 방식" size="sm" onClose={() => setOpen(false)}
      description="이번 요청에만 적용합니다. 작성창에 @team과 작업 방식을 넣고, 편집한 뒤 보낼 수 있습니다.">
      <div className="ss-team-options">
        {workflows.filter((workflow) => !planOnly || workflow.readOnly).map((workflow) => (
          <Button key={workflow.label} onClick={() => select(workflow.prompt)}>{workflow.label}</Button>
        ))}
      </div>
      {error && <p role="alert" className="ss-field__error">작성창 내용을 줄인 뒤 다시 추가하세요.</p>}
    </Dialog>}
  </>;
}
