import { AppWindow, Cpu, Monitor, Unplug, X } from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import type { Terminal } from "../../api";
import type { TerminalConnectionState } from "../../api/terminalSocket";
import type { VmTab } from "../../state/selection";
import { LOCATION_META } from "./environment";

export function terminalTabId(terminalId: string): string {
  return `ss-terminal-tab-${terminalId}`;
}

export function terminalPanelId(terminalId: string): string {
  return `ss-terminal-panel-${terminalId}`;
}

export function hasUnknownSshExit(terminal: Terminal): boolean {
  return terminal.status === "exited" && terminal.environment.kind === "ssh" && terminal.exit_code === 255;
}

export interface TerminalTabsProps {
  dev?: boolean;
  pcView: boolean;
  onChangeView: (view: "terminal" | "pc") => void;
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
  vmTabs: VmTab[];
  onCloseVm: (id: string) => void;
  vmOpen: boolean;
  onToggleVm?: () => void;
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
  dev,
  pcView,
  onChangeView,
  terminals,
  activeId,
  unread,
  connection,
  onSelect,
  onRename,
  onClose,
  newTerminal,
  vmOpen,
  vmTabs,
  onCloseVm,
  onToggleVm,
  artifactName,
}: TerminalTabsProps) {
  const [renaming, setRenaming] = useState<string | null>(null);

  // A restored tab can be outside the horizontal viewport even when its id hasn't changed.
  useEffect(() => {
    if (activeId) {
      document.getElementById(terminalTabId(activeId))?.parentElement?.scrollIntoView?.({
        block: "nearest", inline: "nearest",
      });
    }
  }, [activeId, pcView]);

  function focusTab(terminalId: string) {
    document.getElementById(terminalTabId(terminalId))?.focus();
  }

  const tabs = [...terminals, ...vmTabs];

  function handleKeyDown(event: KeyboardEvent<HTMLButtonElement>, terminal: Terminal | VmTab) {
    const index = tabs.findIndex((item) => item.id === terminal.id);
    let next: Terminal | VmTab | undefined;
    switch (event.key) {
      case "ArrowRight":
        next = tabs[(index + 1) % tabs.length];
        break;
      case "ArrowLeft":
        next = tabs[(index - 1 + tabs.length) % tabs.length];
        break;
      case "Home":
        next = tabs[0];
        break;
      case "End":
        next = tabs[tabs.length - 1];
        break;
      case "F2":
        event.preventDefault();
        if ("environment" in terminal) setRenaming(terminal.id);
        return;
      case "Delete":
        event.preventDefault();
        if ("environment" in terminal) onClose(terminal);
        else onCloseVm(terminal.id);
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
      <div className="ss-tabs__mode" role="group" aria-label="터미널 보기">
        <button type="button" aria-pressed={!pcView} onClick={() => onChangeView("terminal")}>
          <AppWindow size={14} aria-hidden />탭 보기
        </button>
        <button type="button" aria-pressed={pcView} onClick={() => onChangeView("pc")}>
          <Monitor size={14} aria-hidden />PC 보기
        </button>
      </div>
      <div className="ss-tabs__list" role="tablist" aria-label="터미널 세션">
        {terminals.map((terminal, index) => {
          const active = terminal.id === activeId;
          const meta = LOCATION_META[terminal.environment.location] ?? LOCATION_META.local;
          const guestSerial = terminal.vm_id != null;
          const Icon = guestSerial ? Cpu : meta.Icon;
          const exited = terminal.status === "exited";
          const unknownSshExit = hasUnknownSshExit(terminal);
          const exitCode = unknownSshExit ? null : terminal.exit_code;
          const exitLabel = guestSerial
            ? "시리얼 콘솔 연결 종료"
            : unknownSshExit ? "SSH 종료, 원격 결과 확인 불가" : `종료됨 코드 ${exitCode ?? "없음"}`;
          const agent = terminal.controller === "agent";
          const sudo = terminal.sudo_prompt && !exited;
          const disconnected = connection[terminal.id] === "reconnecting";
          const devices = dev || guestSerial || !terminal.disk_allowlist_enabled ? [] : terminal.test_devices ?? [];
          const isArtifact = !guestSerial && terminal.artifact_id != null;
          const locationLabel = guestSerial ? "VM 시리얼 콘솔" : meta.label;
          const description = [
            `${locationLabel} · ${terminal.environment.label}`,
            terminal.environment.detail,
            isArtifact ? `실행 파일: ${artifactName?.(terminal.artifact_id as string) ?? terminal.title}` : null,
            isArtifact && terminal.command ? `명령: ${terminal.command}` : null,
            devices.length > 0 ? `허용 디스크: ${devices.join(", ")}` : null,
            guestSerial ? null : terminal.cwd,
            exited ? exitLabel : null,
            sudo ? "sudo 인증 확인 필요" : agent ? "에이전트 실행 중" : null,
          ]
            .filter(Boolean)
            .join("\n");
          const accessibleName = [
            terminal.title,
            locationLabel,
            sudo ? "sudo 인증 확인 필요" : agent ? "에이전트 실행 중" : null,
            exited ? exitLabel : null,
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
                  tabIndex={active || (vmOpen && index === 0) ? 0 : -1}
                  title={`${description}\n더블클릭하거나 F2를 눌러 이름 변경`}
                  onClick={() => onSelect(terminal.id, true)}
                  onDoubleClick={() => setRenaming(terminal.id)}
                  onKeyDown={(event) => handleKeyDown(event, terminal)}
                >
                  <span className="ss-tab__location" aria-hidden>
                    <Icon size={13} strokeWidth={2.2} />
                  </span>
                  <span className="ss-tab__title">{terminal.title}</span>
                  {sudo && <span className="ss-tab__sudo" aria-hidden>인증 확인</span>}
                  {agent && <span className="ss-tab__agent" aria-hidden title="에이전트 실행 중" />}
                  {!agent && unread.has(terminal.id) && !active && <span className="ss-tab__unread" aria-hidden />}
                  {disconnected && <Unplug size={11} aria-hidden className="ss-tab__offline" />}
                  {exited && (
                    <span className="ss-tab__exit" aria-hidden data-exit={exitTone(exitCode)}>
                      {exitCode ?? "–"}
                    </span>
                  )}
                </button>
              )}
              <button
                type="button"
                className="ss-tab__close"
                tabIndex={active ? 0 : -1}
                aria-label={`${terminal.title} 닫기`}
                title={guestSerial ? "시리얼 콘솔 연결 닫기" : "닫기"}
                onClick={() => onClose(terminal)}
              >
                <X size={12} aria-hidden />
              </button>
            </div>
          );
        })}
        {vmTabs.map((tab, index) => {
          const active = tab.id === activeId;
          const label = `VM ${tab.name}`;
          return (
            <div key={tab.id} className="ss-tab" role="presentation" data-active={active || undefined}>
              <button type="button" role="tab" className="ss-tab__button"
                id={terminalTabId(tab.id)} aria-controls={terminalPanelId(tab.id)}
                aria-selected={active} tabIndex={active || (vmOpen && !terminals.length && !index) ? 0 : -1}
                title={`${label} · ${tab.target.label} · ${tab.machineId ?? tab.vmId}`}
                onClick={() => onSelect(tab.id, false)} onKeyDown={(event) => handleKeyDown(event, tab)}>
                <Cpu size={13} aria-hidden /><span className="ss-tab__title">{label}</span>
              </button>
              <button type="button" className="ss-tab__close" tabIndex={active ? 0 : -1}
                aria-label={`${label} 닫기`} title="보기만 닫기" onClick={() => onCloseVm(tab.id)}>
                <X size={12} aria-hidden />
              </button>
            </div>
          );
        })}
      </div>
      {newTerminal}
      {onToggleVm && (
        <button
          type="button"
          className="ss-tabs__vm"
          aria-pressed={vmOpen}
          title={vmOpen ? "터미널로 돌아가기" : "가상 머신 관리"}
          onClick={onToggleVm}
        >
          <Cpu size={15} aria-hidden />
          가상 머신
        </button>
      )}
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
