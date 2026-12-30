import { ChevronDown, GitBranchPlus, ListChecks } from "lucide-react";
import type { AgentProvider, Workspace } from "../../api";
import { TASK_STATES, type AgentActivity } from "../../state/agentActivity";
import { MenuButton } from "../ui/Menu";
import { ProviderIcon } from "./ProviderIcon";

export interface TaskItem {
  key: string;
  status?: AgentActivity;
  place: string;
  title: string;
  workspace: Workspace;
  provider: AgentProvider;
  current: boolean;
  unavailable: boolean;
}

export function AgentTasks({ items, idleConversations, onShow, onCreate }: {
  items: TaskItem[];
  idleConversations: TaskItem[];
  onShow: (workspace: Workspace, provider: AgentProvider, key: string) => void;
  onCreate?: () => void;
}) {
  if (!items.length && !idleConversations.length && !onCreate) return null;
  const waiting = items.filter((item) => item.status === "awaiting_user").length;
  const running = items.filter((item) => item.status === "running").length;
  const badge = waiting ? `응답 대기 ${waiting}` : running ? `실행 중 ${running}` : null;
  const summary = [
    !items.length && idleConversations.length ? "에이전트 대화" : `에이전트 작업 ${items.length}개`,
    running && `실행 중 ${running}개`,
    waiting && `응답 대기 ${waiting}개`,
  ].filter(Boolean).join(" · ");
  const menuItem = ({ key, status, place, title, workspace, provider, current, unavailable }: TaskItem) => ({
    id: key,
    label: <span title={`${workspace.path}\n${title}`}>{place} · {title}</span>,
    description: [provider.label, status && TASK_STATES[status], unavailable && "Provider 사용 불가"].filter(Boolean).join(" · "),
    icon: <span className="ss-agent-task-icon" data-status={status}><ProviderIcon kind={provider.kind} size={15} /></span>,
    meta: current ? "현재" : undefined,
    disabled: unavailable,
    onSelect: () => onShow(workspace, provider, key),
  });
  return (
    <MenuButton
      label={summary}
      className={`ss-agent__background${waiting > 0 ? " ss-agent__background--approval" : ""}`}
      align="end"
      getSections={() => [
        {
          id: "tasks",
          label: "에이전트 작업",
          items: items.map(menuItem),
        },
        {
          id: "conversations",
          label: "이 Workspace의 대화",
          items: idleConversations.map(menuItem),
        },
        {
          id: "start",
          items: onCreate ? [{
            id: "new-worktree",
            label: "새 Worktree에서 작업…",
            icon: <GitBranchPlus size={15} aria-hidden />,
            onSelect: onCreate,
          }] : [],
        },
      ]}
    >
      {badge ? <span className="ss-agent__background-dot" aria-hidden /> : <ListChecks size={14} aria-hidden />}
      <span aria-hidden>{badge ?? (items.length ? `작업 ${items.length}` : idleConversations.length ? "대화" : "작업")}</span>
      <ChevronDown size={12} aria-hidden />
    </MenuButton>
  );
}
