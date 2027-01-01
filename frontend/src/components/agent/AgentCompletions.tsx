import { ChatPanel, createHttpAgentClient } from "@agent-loom/chat-ui";
import { CircleCheck, X } from "lucide-react";
import { createContext, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import { usePreferences } from "../../state/preferences";
import { useAgentFetch } from "./useAgentChatClient";
import { IconButton } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { useNotify } from "../ui/Toasts";
import "./AgentCompletions.css";

const names = { dev: "Dev", ssd: "SSD", db: "DB", excel: "Excel" };

interface Conversation {
  studio: keyof typeof names;
  projectId: string;
  workspaceId: string;
  providerId: string;
  session: string;
}

interface Completion extends Conversation {
  title: string;
  provider: string;
}

interface Completions {
  add: (item: Completion) => void;
  move: (from: Conversation, workspaceId: string, session: string) => void;
  openers: Map<Conversation["studio"], (target: Conversation) => boolean>;
}

const Context = createContext<Completions | null>(null);
export const useAgentCompletions = () => useContext(Context);

function matches(a: Conversation, b: Conversation) {
  return a.studio === b.studio && a.projectId === b.projectId && a.workspaceId === b.workspaceId &&
    a.providerId === b.providerId && a.session === b.session;
}

/** Keep only identifiers, never a callback or client from a panel that may be evicted. */
export function AgentCompletions({ children, reveal }: {
  children: ReactNode;
  reveal: (studio: "db" | "excel") => void;
}) {
  const [items, setItems] = useState<(Completion & { id: number })[]>([]);
  const [record, setRecord] = useState<Completion | null>(null);
  const nextId = useRef(0);
  const notify = useNotify();
  const api = useMemo<Completions>(() => ({
    openers: new Map(),
    add(item) {
      const id = ++nextId.current;
      setItems(previous => [{ ...item, id }, ...previous]);
    },
    move(from, workspaceId, session) {
      setItems(previous => previous.map(item => matches(item, from) ? { ...item, workspaceId, session } : item));
    },
  }), []);

  function open(item: Completion) {
    const { studio } = item;
    if (studio === "db" || studio === "excel") {
      reveal(studio);
      if (!api.openers.get(studio)?.(item)) setRecord(item);
    } else if (!api.openers.get(studio)?.(item)) {
      notify.error("이 대화의 Workspace 또는 제공자를 사용할 수 없습니다.");
    }
  }

  return (
    <Context.Provider value={api}>
      {children}
      <div className="ss-completions" role="region" aria-label="작업 완료 알림" aria-live="polite">
        {items.map(item => (
          <div className="ss-completion" key={item.id}>
            <button type="button" className="ss-completion__open" onClick={() => open(item)} title={item.title}>
              <CircleCheck size={16} aria-hidden />
              <strong>{names[item.studio]} Studio · {item.provider} 작업 완료</strong>
              <span>{item.title}</span>
            </button>
            <IconButton size="sm" label="완료 알림 닫기" icon={<X size={14} aria-hidden />}
              onClick={() => setItems(previous => previous.filter(entry => entry.id !== item.id))} />
          </div>
        ))}
      </div>
      {record && <DataTranscript item={record} close={() => setRecord(null)} />}
    </Context.Provider>
  );
}

// A previous data scope must never replace the current workbook, source or permissions.
function DataTranscript({ item, close }: { item: Completion; close: () => void }) {
  const fetch = useAgentFetch();
  const { resolvedTheme } = usePreferences();
  const baseUrl = `/${item.studio}-agent/${encodeURIComponent(item.workspaceId)}/${encodeURIComponent(item.providerId)}`;
  const client = useMemo(() => createHttpAgentClient({ baseUrl, fetch }), [baseUrl, fetch]);
  return (
    <Dialog title={`${names[item.studio]} Studio · 대화 기록`} size="lg" className="ss-agent-delegation" onClose={close}>
      <ChatPanel client={client} sessionId={item.session} theme={resolvedTheme} showTodos={false} readOnly renderUserMarkdown />
    </Dialog>
  );
}
