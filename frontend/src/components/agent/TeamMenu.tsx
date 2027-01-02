import { ChatChip } from "@agent-loom/chat-ui";
import { Users } from "lucide-react";
import { useState } from "react";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import "./TeamMenu.css";

// Consume the command separator without removing indentation from the task.
const teamPrefix = /^\s*@team(?:\r?\n(?:\r?\n)?|\s|$)/;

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

function taskBody(value: string) {
  if (!isTeamRequest(value)) return value;
  const end = value.indexOf("\n");
  if (end !== -1 && value[end + 1] === "\n") {
    const header = value.slice(0, end);
    // Older drafts used just the unedited prompt, without the workflow name.
    const generated = workflows.some(({ label, prompt }) =>
      (header.startsWith(`@team [${label} · `) && header.endsWith("]")) || header === `@team ${prompt}`);
    if (generated) return value.slice(end + 2);
  }
  return value.replace(teamPrefix, "");
}

export function TeamMenu({ planOnly, disabled, draft }: {
  planOnly: boolean;
  disabled: boolean;
  draft: { value: string; onChange: (value: string) => void };
}) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState(false);

  function select({ label, prompt }: typeof workflows[number]) {
    const next = `@team [${label} · ${prompt}]\n\n${taskBody(draft.value)}`;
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
      description="이번 요청에만 적용합니다. 다시 선택하면 첫 줄의 작업 방식이 교체됩니다. 요청은 빈 줄 아래에 작성하세요.">
      <div className="ss-team-options">
        {workflows.filter((workflow) => !planOnly || workflow.readOnly).map((workflow) => (
          <Button key={workflow.label} onClick={() => select(workflow)}>{workflow.label}</Button>
        ))}
      </div>
      {error && <p role="alert" className="ss-field__error">작성창 내용을 줄인 뒤 다시 추가하세요.</p>}
    </Dialog>}
  </>;
}
