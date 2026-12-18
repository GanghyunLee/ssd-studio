import { Copy, Pencil, Play, ScrollText, SquareTerminal, Trash, TriangleExclamationPoint, X } from "lucide-react";
import { useId } from "react";
import type { Artifact, Environment, ExecResult, Terminal } from "../../api";
import { Button, IconButton } from "../ui/Button";
import { Badge, InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { useNotify } from "../ui/Toasts";
import { EnvironmentBadge } from "../terminal/environment";
import { joinArgs, splitArgs } from "./args";

export type CaptureState =
  | { status: "running"; args: string[] }
  | { status: "done"; args: string[]; result: ExecResult }
  | { status: "error"; args: string[]; error: unknown };

/**
 * Where "터미널에서 실행" goes: the active terminal, a new one (with the reason), or nowhere: the
 * server never opens a new SSH terminal for an artifact, since its login prompt would receive the
 * command (e.g. as the password).
 */
export type TerminalTarget =
  | { kind: "current"; terminal: Terminal }
  | { kind: "new"; reason: string }
  | { kind: "none"; reason: string };

export function terminalTarget(artifact: Artifact, active: Terminal | null, remote = false): TerminalTarget {
  const fallback = (reason: string): TerminalTarget =>
    remote
      ? { kind: "none", reason: `${reason.replace(/ 새 터미널을 열어 실행합니다\.$/, "")} SSH 산출물은 같은 호스트에 로그인된 터미널 탭을 선택한 뒤 실행하세요.` }
      : { kind: "new", reason };
  if (!active) return fallback("열린 터미널이 없어 새 터미널을 열어 실행합니다.");
  if (active.environment.id !== artifact.environment_id) {
    return fallback(`"${active.title}" 터미널과 실행 환경이 달라 새 터미널을 열어 실행합니다.`);
  }
  if (active.status !== "running") {
    return fallback(`"${active.title}" 터미널이 종료되어 새 터미널을 열어 실행합니다.`);
  }
  if (active.controller === "agent") {
    return fallback(`"${active.title}" 터미널은 에이전트가 사용 중이라 새 터미널을 열어 실행합니다.`);
  }
  return { kind: "current", terminal: active };
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.max(0, Math.round(ms))}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}초`;
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return `${minutes}분 ${seconds}초`;
}

export interface ArtifactRunnerProps {
  artifact: Artifact;
  /** The artifact's environment; `undefined` while unknown or when it is not listed. */
  environment: Environment | undefined;
  /** The environment list loaded, so a missing environment really is missing. */
  environmentsReady: boolean;
  extraArgs: string;
  onExtraArgsChange: (text: string) => void;
  target: TerminalTarget;
  terminalBusy: boolean;
  onRunInTerminal: () => void;
  capture: CaptureState | undefined;
  onCapture: () => void;
  onCancelCapture: () => void;
  onEdit: () => void;
  onDelete: () => void;
}

/** Selected artifact: details, extra arguments, the two run actions and the last capture. */
export function ArtifactRunner({
  artifact,
  environment,
  environmentsReady,
  extraArgs,
  onExtraArgsChange,
  target,
  terminalBusy,
  onRunInTerminal,
  capture,
  onCapture,
  onCancelCapture,
  onEdit,
  onDelete,
}: ArtifactRunnerProps) {
  const headingId = useId();
  const extra = splitArgs(extraArgs);
  const preview = joinArgs([artifact.path, ...artifact.args, ...extra]);
  const capturing = capture?.status === "running";

  let blocked: string | null = null;
  if (environment && !environment.available) {
    blocked = `실행 환경 "${environment.label}"을(를) 사용할 수 없습니다${environment.detail ? `: ${environment.detail}` : "."}`;
  } else if (!environment && environmentsReady) {
    blocked = `등록된 실행 환경(${artifact.environment_id})을 찾을 수 없습니다. 편집에서 실행 환경을 다시 선택하세요.`;
  }

  return (
    <section className="ss-artifact-runner" aria-labelledby={headingId}>
      <header className="ss-artifact-runner__header">
        <div className="ss-artifact-runner__title">
          <h3 id={headingId} className="ss-truncate" title={artifact.name}>
            {artifact.name}
          </h3>
          {environment ? (
            <EnvironmentBadge environment={environment} />
          ) : (
            <Badge tone="subtle">{artifact.environment_id}</Badge>
          )}
        </div>
        <IconButton label="편집" size="sm" icon={<Pencil size={14} aria-hidden />} onClick={onEdit} />
        <IconButton label="삭제" size="sm" tone="danger" icon={<Trash size={14} aria-hidden />} onClick={onDelete} />
      </header>

      {artifact.description && <p className="ss-artifact-runner__description">{artifact.description}</p>}
      {artifact.cwd && (
        <p className="ss-artifact-runner__meta">
          작업 폴더 <code className="ss-mono">{artifact.cwd}</code>
        </p>
      )}

      <Field
        label="추가 인자"
        optional
        hint={'기본 인자 뒤에 붙습니다. 공백이 든 인자는 "따옴표"로 묶으세요.'}
      >
        <input
          className="ss-input ss-input--mono"
          value={extraArgs}
          onChange={(event) => onExtraArgsChange(event.currentTarget.value)}
          spellCheck={false}
          autoComplete="off"
        />
      </Field>

      <div className="ss-artifact-runner__preview">
        <span className="ss-artifact-runner__preview-label">실행 명령</span>
        <code className="ss-mono">{preview}</code>
      </div>

      {blocked && (
        <p className="ss-artifact-runner__blocked" role="note">
          <TriangleExclamationPoint size={13} aria-hidden />
          {blocked}
        </p>
      )}

      <div className="ss-artifact-runner__actions">
        <Button
          variant="primary"
          icon={<SquareTerminal size={14} aria-hidden />}
          busy={terminalBusy}
          disabled={blocked !== null || target.kind === "none"}
          onClick={onRunInTerminal}
        >
          터미널에서 실행
        </Button>
        {capturing ? (
          <>
            <Button busy>결과 캡처 중…</Button>
            <Button
              variant="ghost"
              icon={<X size={14} aria-hidden />}
              title="결과를 더 기다리지 않습니다. 서버에서 이미 시작된 프로세스는 제한 시간까지 계속될 수 있습니다."
              onClick={onCancelCapture}
            >
              기다리지 않기
            </Button>
          </>
        ) : (
          <Button icon={<ScrollText size={14} aria-hidden />} disabled={blocked !== null} onClick={onCapture}>
            결과 캡처
          </Button>
        )}
      </div>
      <p className="ss-artifact-runner__target">
        {target.kind === "current" ? (
          <>
            <Play size={11} aria-hidden /> 현재 터미널 "{target.terminal.title}"에서 실행합니다.
          </>
        ) : (
          target.reason
        )}{" "}
        결과 캡처는 터미널 없이 실행해 stdout과 stderr를 따로 모읍니다.
      </p>

      {capture && <CaptureView capture={capture} />}
    </section>
  );
}

function CaptureView({ capture }: { capture: CaptureState }) {
  if (capture.status === "running") {
    return (
      <div className="ss-artifact-result ss-artifact-result--running" role="status">
        실행 중… 끝나면 종료 코드와 출력이 여기에 표시됩니다.
      </div>
    );
  }
  if (capture.status === "error") {
    return (
      <div className="ss-artifact-result">
        <InlineError title="실행하지 못했습니다" error={capture.error} />
      </div>
    );
  }
  const { result, args } = capture;
  return (
    <div className="ss-artifact-result" aria-label="캡처 결과">
      <div className="ss-artifact-result__summary" role="status">
        {result.exit_code === null ? (
          <Badge tone="warning">종료 코드 없음</Badge>
        ) : (
          <Badge tone={result.exit_code === 0 ? "success" : "danger"}>종료 코드 {result.exit_code}</Badge>
        )}
        <span className="ss-artifact-result__duration">{formatDuration(result.duration_ms)}</span>
        {result.timed_out && <Badge tone="warning">시간 초과</Badge>}
        {result.truncated && (
          <Badge tone="warning" title="출력이 너무 길어 일부만 보관되었습니다.">
            출력 잘림
          </Badge>
        )}
        {args.length > 0 && (
          <span className="ss-artifact-result__args ss-truncate" title={joinArgs(args)}>
            추가 인자 <code className="ss-mono">{joinArgs(args)}</code>
          </span>
        )}
      </div>
      <div className="ss-artifact-result__panes">
        <OutputPane label="stdout" text={result.stdout} />
        <OutputPane label="stderr" text={result.stderr} tone="danger" />
      </div>
    </div>
  );
}

function OutputPane({ label, text, tone }: { label: string; text: string; tone?: "danger" }) {
  const notify = useNotify();
  const empty = text.length === 0;

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      notify.info(`${label}을(를) 복사했습니다.`);
    } catch (error) {
      notify.error(`${label}을(를) 복사하지 못했습니다`, error);
    }
  }

  return (
    <div className="ss-artifact-output" data-tone={!empty ? tone : undefined}>
      <div className="ss-artifact-output__header">
        <span className="ss-artifact-output__label">{label}</span>
        <IconButton
          label={`${label} 복사`}
          size="sm"
          icon={<Copy size={12} aria-hidden />}
          disabled={empty}
          onClick={() => void copy()}
        />
      </div>
      {empty ? (
        <p className="ss-artifact-output__empty">출력 없음</p>
      ) : (
        <pre className="ss-artifact-output__text" tabIndex={0} aria-label={`${label} 출력`}>
          {text}
        </pre>
      )}
    </div>
  );
}
