import { useId, useState, type FormEvent } from "react";
import {
  errorMessage,
  type Artifact,
  type ArtifactInput,
  type ArtifactKind,
  type Environment,
} from "../../api";
import { useEnvironments } from "../../state/catalog";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { Field } from "../ui/Field";
import { groupEnvironments, LOCATION_META } from "../terminal/environment";
import { cleanPath } from "../paths";
import { joinArgs, splitArgs } from "./args";
import { isCmdEnvironment, MAX_COMMAND_LENGTH, normalizeNewlines, sshHostId } from "./artifactText";

interface ArtifactPrefillBase {
  environmentId: string;
  /** Empty: the workspace folder at run time. */
  cwd: string;
  name: string;
  /** Extra help under 작업 폴더 (Claude shell calls: the folder the agent used may differ). */
  cwdHint?: string;
}

/** Values from an agent command pin or executable proposal (architecture.md §9.4). */
export type ArtifactPrefill = ArtifactPrefillBase & (
  | { kind: "command"; command: string }
  | { kind: "program"; path: string }
);

export interface ArtifactEditorProps {
  projectId: string;
  /** Shown in the dialog so it is clear where the artifact is registered. */
  projectName?: string;
  /** `null` registers a new artifact. */
  artifact: Artifact | null;
  /** Preselected environment for a new artifact (e.g. the active terminal's). */
  defaultEnvironmentId?: string;
  /** Fields filled from an agent command pin or a registration proposal. */
  prefill?: ArtifactPrefill;
  onSaved?: (artifact: Artifact) => void;
  onClose: () => void;
}

interface FormState {
  name: string;
  kind: ArtifactKind;
  path: string;
  args: string;
  command: string;
  environmentId: string;
  cwd: string;
  description: string;
}

export const ARTIFACT_KIND_LABELS: Record<ArtifactKind, string> = {
  program: "실행 파일 경로",
  command: "명령 줄",
};

const CWD_HINT = "비워 두면 실행할 때 선택된 Workspace 폴더(SSH는 원격 로그인 폴더)입니다.";
const COMMAND_HINT = "이 실행 환경의 셸 문법 그대로 실행합니다. 경로를 바꾸지 않습니다.";
export const CONTROL_CHAR_ERROR = "탭이나 줄바꿈 같은 제어 문자는 쓸 수 없습니다.";
export const COMMAND_CONTROL_CHAR_ERROR = "명령 줄에는 줄바꿈 말고 탭 같은 제어 문자를 쓸 수 없습니다.";
const COMMAND_MIN_ROWS = 3;
const COMMAND_MAX_ROWS = 16;

/** Name, path, folder and arguments take no control characters (the server's check, §9.1). */
function hasControlChars(text: string): boolean {
  return /[\x00-\x1f\x7f]/.test(text);
}

/** A command allows line breaks only (`\r` is stored as `\n`); pass it normalised. */
function hasCommandControlChars(command: string): boolean {
  return /[\x00-\x09\x0b-\x1f\x7f]/.test(command);
}

export const CMD_MULTILINE_ERROR = "CMD 셸은 첫 줄만 실행하므로 명령 줄을 한 줄로 입력하세요.";

function initialForm(artifact: Artifact | null, prefill: ArtifactPrefill | undefined, environmentId: string): FormState {
  if (prefill) {
    return {
      name: prefill.name,
      kind: prefill.kind,
      path: prefill.kind === "program" ? prefill.path : "",
      args: "",
      command: prefill.kind === "command" ? prefill.command : "",
      environmentId: prefill.environmentId,
      cwd: prefill.cwd,
      description: "",
    };
  }
  return {
    name: artifact?.name ?? "",
    kind: artifact?.kind ?? "program",
    path: artifact?.path ?? "",
    args: artifact ? joinArgs(artifact.args) : "",
    command: artifact?.command ?? "",
    environmentId: artifact?.environment_id ?? environmentId,
    cwd: artifact?.cwd ?? "",
    description: artifact?.description ?? "",
  };
}

/** Register or edit an artifact, with optional values from the agent. */
export function ArtifactEditor({
  projectId,
  projectName,
  artifact,
  defaultEnvironmentId,
  prefill,
  onSaved,
  onClose,
}: ArtifactEditorProps) {
  const api = useApi();
  const environments = useEnvironments();
  const formId = useId();
  const firstAvailable = environments.data?.find((environment) => environment.available)?.id ?? "";
  const [form, setForm] = useState<FormState>(() =>
    initialForm(artifact, prefill, defaultEnvironmentId ?? firstAvailable),
  );
  const [submitted, setSubmitted] = useState(false);
  const [saving, setSaving] = useState(false);
  const [serverError, setServerError] = useState<unknown>(null);

  // The environment list may arrive after the dialog opened: preselect once it does.
  const environmentId = form.environmentId || (artifact || prefill ? "" : firstAvailable);

  // An SSH host's shell decides whether a multi-line command can run there.
  const isSsh = sshHostId(environmentId) !== null;
  const sshHosts = useResource(isSsh ? "artifact-editor-ssh-hosts" : null, (signal) => api.listSshHosts(signal));
  const command = normalizeNewlines(form.command).trim();
  const cmdShell = isCmdEnvironment(environmentId, environments.data, isSsh ? sshHosts.data : undefined);

  // Shown as soon as they apply: what the server would refuse anyway (control characters, length,
  // several lines for cmd). Missing values only after the first save attempt.
  const invalid = {
    // Checked on the values sent (trimmed; whitespace between arguments only separates them).
    name: hasControlChars(form.name.trim()) ? CONTROL_CHAR_ERROR : null,
    path: form.kind === "program" && hasControlChars(cleanPath(form.path)) ? CONTROL_CHAR_ERROR : null,
    args: form.kind === "program" && splitArgs(form.args).some(hasControlChars) ? CONTROL_CHAR_ERROR : null,
    command:
      form.kind !== "command"
        ? null
        : hasCommandControlChars(command)
          ? COMMAND_CONTROL_CHAR_ERROR
          : command.length > MAX_COMMAND_LENGTH
            ? `명령 줄은 ${MAX_COMMAND_LENGTH.toLocaleString("ko-KR")}자까지 입력할 수 있습니다.`
            : cmdShell && command.includes("\n")
              ? CMD_MULTILINE_ERROR
              : null,
    cwd: hasControlChars(cleanPath(form.cwd)) ? CONTROL_CHAR_ERROR : null,
  };
  const required = {
    name: form.name.trim() ? null : "이름을 입력하세요.",
    path: form.kind === "program" && !cleanPath(form.path) ? "실행 파일 경로를 입력하세요." : null,
    command: form.kind === "command" && !command ? "명령 줄을 입력하세요." : null,
    environment: environmentId ? null : "실행 환경을 선택하세요.",
  };
  const hasErrors = [...Object.values(invalid), ...Object.values(required)].some(Boolean);
  const errorOf = (field: keyof typeof invalid | keyof typeof required) =>
    (field in invalid ? invalid[field as keyof typeof invalid] : null) ??
    (submitted && field in required ? required[field as keyof typeof required] : null);
  const commandLines = command ? command.split("\n").length : 0;

  function update(patch: Partial<FormState>) {
    setForm((previous) => ({ ...previous, ...patch }));
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setSubmitted(true);
    if (hasErrors) return;
    const common = {
      name: form.name.trim(),
      environment_id: environmentId,
      cwd: cleanPath(form.cwd) || null,
      description: form.description.trim() || null,
    };
    // Only the chosen kind's fields: the server rejects the other kind's (422).
    const input: ArtifactInput =
      form.kind === "command"
        ? { ...common, kind: "command", command }
        : { ...common, kind: "program", path: cleanPath(form.path), args: splitArgs(form.args) };
    setSaving(true);
    setServerError(null);
    try {
      const saved = artifact
        ? await api.updateArtifact(projectId, artifact.id, input)
        : await api.createArtifact(projectId, input);
      onSaved?.(saved);
      onClose();
    } catch (error) {
      setServerError(error);
      setSaving(false);
    }
  }

  const listed = environments.data ?? [];
  const missing = environmentId && !listed.some((environment) => environment.id === environmentId);
  const environmentHint =
    environments.status === "loading"
      ? "실행 환경 목록을 불러오는 중…"
      : environments.status === "error"
        ? `실행 환경 목록을 불러오지 못했습니다: ${errorMessage(environments.error)}`
        : listed.find((environment) => environment.id === environmentId)?.detail;
  const title = artifact ? "실행 파일 편집"
    : prefill?.kind === "command" ? "에이전트 명령 고정"
      : prefill?.kind === "program" ? "실행 파일 등록 확인" : "실행 파일 추가";

  return (
    <Dialog
      title={title}
      description="등록한 항목은 터미널의 + 메뉴에서 실행합니다."
      onClose={onClose}
      closeDisabled={saving}
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={saving}>
            취소
          </Button>
          <Button variant="primary" type="submit" form={formId} busy={saving}>
            {artifact ? "저장" : "등록"}
          </Button>
        </>
      }
    >
      <form id={formId} className="ss-form-grid" onSubmit={(event) => void handleSubmit(event)} noValidate>
        {projectName && (
          <p className="ss-artifact-editor__project ss-field--wide">
            프로젝트 <strong>{projectName}</strong>
          </p>
        )}
        <Field label="이름" error={errorOf("name")}>
          <input
            className="ss-input"
            value={form.name}
            onChange={(event) => update({ name: event.currentTarget.value })}
            placeholder="예: nvme-cli 빌드"
            autoComplete="off"
          />
        </Field>
        <Field label="실행 환경" error={errorOf("environment")} hint={environmentHint}>
          <select
            className="ss-select"
            value={environmentId}
            onChange={(event) => update({ environmentId: event.currentTarget.value })}
          >
            {!environmentId && <option value="">선택하세요</option>}
            {missing && <option value={environmentId}>{environmentId} (목록에 없음)</option>}
            {groupEnvironments(listed).map((group) => (
              <optgroup key={group.location} label={LOCATION_META[group.location].label}>
                {group.environments.map((environment: Environment) => (
                  <option key={environment.id} value={environment.id} disabled={!environment.available}>
                    {environment.label}
                    {environment.available ? "" : " (사용 불가)"}
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
        </Field>
        <fieldset className="ss-fieldset ss-field--wide">
          <legend className="ss-field__label">종류</legend>
          <div className="ss-radio-row">
            {(["program", "command"] as const).map((kind) => (
              <label key={kind}>
                <input
                  type="radio"
                  name={`${formId}-kind`}
                  checked={form.kind === kind}
                  onChange={() => update({ kind })}
                />
                {ARTIFACT_KIND_LABELS[kind]}
              </label>
            ))}
          </div>
        </fieldset>
        {form.kind === "program" ? (
          <>
            <Field
              label="경로"
              className="ss-field--wide"
              error={errorOf("path")}
              hint={isSsh ? "SSH 호스트의 경로를 입력하세요." :
                "상대 경로는 실행 시 선택한 Workspace 기준입니다. 이름만 입력하면 PATH에서 찾습니다." +
                (environmentId.startsWith("wsl:") ? " WSL은 Windows 경로를 /mnt/…로 변환합니다." : "")}
            >
              <input
                className="ss-input ss-input--mono"
                value={form.path}
                onChange={(event) => update({ path: event.currentTarget.value })}
                spellCheck={false}
                autoComplete="off"
              />
            </Field>
            <Field
              label="기본 인자"
              optional
              className="ss-field--wide"
              error={errorOf("args")}
              hint={'공백으로 구분합니다. 공백이 든 인자는 "따옴표"로 묶으세요.'}
            >
              <input
                className="ss-input ss-input--mono"
                value={form.args}
                onChange={(event) => update({ args: event.currentTarget.value })}
                spellCheck={false}
                autoComplete="off"
              />
            </Field>
          </>
        ) : (
          <Field
            label="명령 줄"
            className="ss-field--wide"
            error={errorOf("command")}
            hint={COMMAND_HINT}
          >
            <textarea
              className="ss-textarea ss-input--mono ss-artifact-editor__command"
              // Grows with the command up to a cap, then scrolls.
              rows={Math.min(Math.max(normalizeNewlines(form.command).split("\n").length, COMMAND_MIN_ROWS), COMMAND_MAX_ROWS)}
              value={form.command}
              onChange={(event) => update({ command: event.currentTarget.value })}
              spellCheck={false}
              autoComplete="off"
            />
          </Field>
        )}
        {form.kind === "command" && (
          <p
            className="ss-field__hint ss-field--wide ss-artifact-editor__count"
            data-over={command.length > MAX_COMMAND_LENGTH || undefined}
            aria-live="polite"
          >
            {commandLines}줄 · {command.length.toLocaleString("ko-KR")} / {MAX_COMMAND_LENGTH.toLocaleString("ko-KR")}자
          </p>
        )}
        <Field
          label="작업 폴더"
          optional
          className="ss-field--wide"
          error={errorOf("cwd")}
          hint={prefill?.cwdHint ? `${CWD_HINT} ${prefill.cwdHint}` : CWD_HINT}
        >
          <input
            className="ss-input ss-input--mono"
            value={form.cwd}
            onChange={(event) => update({ cwd: event.currentTarget.value })}
            spellCheck={false}
            autoComplete="off"
          />
        </Field>
        <Field label="설명" optional className="ss-field--wide">
          <textarea
            className="ss-textarea"
            rows={2}
            value={form.description}
            onChange={(event) => update({ description: event.currentTarget.value })}
          />
        </Field>
        {serverError !== null && (
          <p className="ss-field__error ss-field--wide" role="alert">
            {errorMessage(serverError)}
          </p>
        )}
      </form>
    </Dialog>
  );
}
