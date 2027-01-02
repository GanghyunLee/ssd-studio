import { CircleStop, RotateCw, X } from "lucide-react";
import type { Terminal } from "../../api";
import { Button, IconButton } from "../ui/Button";

export function hasUnknownSshExit(terminal: Terminal): boolean {
  return terminal.status === "exited" && terminal.environment.kind === "ssh" && terminal.exit_code === 255;
}

const RUN_LABELS = {
  running: "실행 중",
  completed: "실행 종료",
  cancelled: "실행 취소",
  timed_out: "시간 초과 · 실행이 계속될 수 있습니다",
  shell_exited: "실행 중 셸 종료",
  unknown: "실행 결과 확인 불가",
} as const;

export function TerminalResult({
  terminal,
  reopening,
  onReopen,
  onOpenSsh,
  rerunning,
  onRerun,
  onClose,
}: {
  terminal: Terminal;
  reopening: boolean;
  onReopen: () => void;
  onOpenSsh?: () => void;
  /** A "다시 실행" request is in flight: the button is busy until it settles. */
  rerunning: boolean;
  onRerun: () => void;
  onClose: () => void;
}) {
  if (terminal.vm_id != null) {
    return (
      <div className="ss-terminal-exited" role="status">
        <CircleStop size={14} aria-hidden />
        <span>시리얼 콘솔 연결이 종료되었습니다 · 탭 줄의 가상 머신에서 상태를 확인하세요.</span>
        <span className="ss-terminal-exited__spacer" />
        <IconButton size="sm" label="탭 닫기" icon={<X size={14} aria-hidden />} onClick={onClose} />
      </div>
    );
  }
  const run = terminal.artifact_run;
  const sameTab = terminal.artifact_rerun === "same_tab";
  const disconnected = hasUnknownSshExit(terminal);
  const code = run ? run.exit_code : disconnected ? null : terminal.exit_code;
  const shellCode = run && terminal.status === "exited" ? terminal.exit_code : null;
  const failed = code !== null && code !== 0;
  let label = "프로세스 종료";
  if (terminal.ssh_start_error) {
    label = terminal.ssh_start_error;
  } else if (disconnected && !terminal.deployment) {
    label = "SSH 종료 · 원격 실행 결과 확인 불가";
  } else if (terminal.deployment?.execution === "unknown") {
    label = "터미널 연결 종료";
  } else if (run) {
    label = RUN_LABELS[run.status];
    if (terminal.status === "exited" && run.status !== "shell_exited") label = `셸 종료 · ${label}`;
  }
  return (
    <div className="ss-terminal-exited" role="status">
      <CircleStop size={14} aria-hidden data-failed={failed || undefined} className="ss-terminal-exited__icon" />
      <span>
        {label}
        {!terminal.deployment && code !== null && (
          <>
            {" "}
            · 종료 코드 <code>{code}</code>
          </>
        )}
        {shellCode !== null && <> · 셸 종료 코드 <code>{shellCode}</code></>}
        {sameTab && terminal.status === "running" && !terminal.artifact_ready && run?.status !== "running" && (
          <> · 셸 프롬프트 대기 중. 필요하면 Ctrl+C로 중단하세요.</>
        )}
      </span>
      <span className="ss-terminal-exited__spacer" />
      {terminal.status === "exited" && (
        <IconButton size="sm" label="탭 닫기" icon={<X size={14} aria-hidden />} onClick={onClose} />
      )}
      {terminal.ssh_start_error && onOpenSsh && (
        <Button size="sm" variant="secondary" onClick={onOpenSsh}>기본 OpenSSH로 다시 열기</Button>
      )}
      {terminal.deployment ? null : terminal.artifact_id != null ? (
        <Button
          size="sm"
          variant="secondary"
          icon={<RotateCw size={13} aria-hidden />}
          disabled={sameTab ? !terminal.artifact_ready : !terminal.environment.available}
          busy={rerunning}
          onClick={onRerun}
        >
          {sameTab ? "다시 실행" : "새 탭에서 다시 실행"}
        </Button>
      ) : (
        <Button size="sm" variant="secondary" disabled={!terminal.environment.available} busy={reopening} onClick={onReopen}>
          같은 환경으로 새 터미널
        </Button>
      )}
    </div>
  );
}
