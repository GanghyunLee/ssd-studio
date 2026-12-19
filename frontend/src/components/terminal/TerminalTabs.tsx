import { Unplug, X } from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import type { Terminal } from "../../api";
import type { TerminalConnectionState } from "../../api/terminalSocket";
import { environmentRole, LOCATION_META, RoleBadge, ROLE_META } from "./environment";

export function terminalTabId(terminalId: string): string {
  return `ss-terminal-tab-${terminalId}`;
}

export function terminalPanelId(terminalId: string): string {
  return `ss-terminal-panel-${terminalId}`;
}

export interface TerminalTabsProps {
  terminals: Terminal[];
  activeId: string | null;
  /** Background tabs that printed output since they were last shown. */
  unread: ReadonlySet<string>;
  connection: Readonly<Record<string, TerminalConnectionState>>;
  onSelect: (terminalId: string, focusTerminal: boolean) => void;
  onRename: (terminalId: string, title: string) => Promise<void>;
  onClose: (terminal: Terminal) => void;
  /** The "+" menu. */
  newTerminal: ReactNode;
  /**
   * Name of an artifact terminal's artifact, looked up in its project's list; `undefined` when not
   * known (deleted, other project), then the tab title stands in.
   */
  artifactName?: (artifactId: string) => string | undefined;
}

/** Exit badge state: 0 succeeded, anything else failed, no code unknown (shown as "–"). */
export function exitTone(exitCode: number | null): "ok" | "failed" | "unknown" {
  if (exitCode === null || exitCode === undefined) return "unknown";
  return exitCode === 0 ? "ok" : "failed";
}

/** Tab strip (ARIA tabs with automatic activation; F2 renames, Delete closes). */
export function TerminalTabs({
  terminals,
  activeId,
  unread,
  connection,
  onSelect,
  onRename,
  onClose,
  newTerminal,
  artifactName,
}: TerminalTabsProps) {
  const [renaming, setRenaming] = useState<string | null>(null);

  function focusTab(terminalId: string) {
    document.getElementById(terminalTabId(terminalId))?.focus();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLButtonElement>, terminal: Terminal) {
    const index = terminals.findIndex((item) => item.id === terminal.id);
    let next: Terminal | undefined;
    switch (event.key) {
      case "ArrowRight":
        next = terminals[(index + 1) % terminals.length];
        break;
      case "ArrowLeft":
        next = terminals[(index - 1 + terminals.length) % terminals.length];
        break;
      case "Home":
        next = terminals[0];
        break;
      case "End":
        next = terminals[terminals.length - 1];
        break;
      case "F2":
        event.preventDefault();
        setRenaming(terminal.id);
        return;
      case "Delete":
        event.preventDefault();
        onClose(terminal);
        return;
      case "Enter":
        event.preventDefault();
        onSelect(terminal.id, true);
        return;
      default:
        return;
    }
    event.preventDefault();
    if (next) {
      onSelect(next.id, false);
      focusTab(next.id);
    }
  }

  return (
    <div className="ss-tabs">
      <div className="ss-tabs__list" role="tablist" aria-label="터미널 세션">
        {terminals.map((terminal) => {
          const active = terminal.id === activeId;
          const meta = LOCATION_META[terminal.environment.location] ?? LOCATION_META.local;
          const { Icon } = meta;
          const exited = terminal.status === "exited";
          const agent = terminal.controller === "agent";
          const disconnected = connection[terminal.id] === "reconnecting";
          const role = environmentRole(terminal.environment);
          const devices = terminal.test_devices ?? [];
          const isArtifact = terminal.artifact_id != null;
          const description = [
            `${meta.label} · ${terminal.environment.label} · ${ROLE_META[role].label}`,
            terminal.environment.detail,
            isArtifact ? `실행 파일: ${artifactName?.(terminal.artifact_id as string) ?? terminal.title}` : null,
            isArtifact && terminal.command ? `명령: ${terminal.command}` : null,
            role === "test" && devices.length > 0 ? `테스트 SSD: ${devices.join(", ")}` : null,
            terminal.cwd,
            exited ? `종료됨 (코드 ${terminal.exit_code ?? "?"})` : null,
            agent ? "에이전트 실행 중" : null,
          ]
            .filter(Boolean)
            .join("\n");
          const accessibleName = [
            terminal.title,
            meta.label,
            // Development is the default; only a test PC is called out to screen readers.
            role === "test" ? ROLE_META.test.label : null,
            agent ? "에이전트 실행 중" : null,
            exited ? `종료됨 코드 ${terminal.exit_code ?? "없음"}` : null,
            unread.has(terminal.id) ? "새 출력" : null,
          ]
            .filter(Boolean)
            .join(", ");
          return (
            <div
              key={terminal.id}
              className="ss-tab"
              role="presentation"
              data-active={active || undefined}
              data-location={terminal.environment.location}
              data-role={role}
              data-exited={exited || undefined}
              data-agent={agent || undefined}
              data-artifact={isArtifact || undefined}
            >
              {renaming === terminal.id ? (
                <RenameField
                  initial={terminal.title}
                  onDone={async (title) => {
                    setRenaming(null);
                    if (title !== null && title !== terminal.title) await onRename(terminal.id, title);
                    focusTab(terminal.id);
                  }}
                />
              ) : (
                <button
                  type="button"
                  role="tab"
                  id={terminalTabId(terminal.id)}
                  className="ss-tab__button"
                  aria-selected={active}
                  aria-controls={terminalPanelId(terminal.id)}
                  aria-label={accessibleName}
                  tabIndex={active ? 0 : -1}
                  title={`${description}\n더블클릭하거나 F2를 눌러 이름 변경`}
                  onClick={() => onSelect(terminal.id, true)}
                  onDoubleClick={() => setRenaming(terminal.id)}
                  onKeyDown={(event) => handleKeyDown(event, terminal)}
                >
                  <span className="ss-tab__location" aria-hidden>
                    <Icon size={13} strokeWidth={2.2} />
                  </span>
                  <span className="ss-tab__title">{terminal.title}</span>
                  <RoleBadge role={role} className="ss-tab__role" />
                  {agent && <span className="ss-tab__agent" aria-hidden title="에이전트 실행 중" />}
                  {!agent && unread.has(terminal.id) && !active && <span className="ss-tab__unread" aria-hidden />}
                  {disconnected && <Unplug size={11} aria-hidden className="ss-tab__offline" />}
                  {exited && (
                    <span className="ss-tab__exit" aria-hidden data-exit={exitTone(terminal.exit_code)}>
                      {terminal.exit_code ?? "–"}
                    </span>
                  )}
                </button>
              )}
              <button
                type="button"
                className="ss-tab__close"
                tabIndex={active ? 0 : -1}
                aria-label={`${terminal.title} 닫기`}
                title="닫기"
                onClick={() => onClose(terminal)}
              >
                <X size={12} aria-hidden />
              </button>
            </div>
          );
        })}
      </div>
      {newTerminal}
    </div>
  );
}

function RenameField({ initial, onDone }: { initial: string; onDone: (title: string | null) => void }) {
  const [value, setValue] = useState(initial);
  const inputRef = useRef<HTMLInputElement>(null);
  const done = useRef(false);

  useEffect(() => {
    inputRef.current?.select();
  }, []);

  function finish(title: string | null) {
    if (done.current) return;
    done.current = true;
    onDone(title === null || !title.trim() ? null : title.trim());
  }

  return (
    <input
      ref={inputRef}
      className="ss-tab__rename"
      value={value}
      aria-label="터미널 이름"
      onChange={(event) => setValue(event.target.value)}
      onKeyDown={(event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          finish(value);
        } else if (event.key === "Escape") {
          event.preventDefault();
          finish(null);
        }
      }}
      onBlur={() => finish(value)}
    />
  );
}
