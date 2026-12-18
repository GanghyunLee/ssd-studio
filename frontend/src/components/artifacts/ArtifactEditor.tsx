import { useId, useState, type FormEvent } from "react";
import { errorMessage, type Artifact, type ArtifactInput, type Environment } from "../../api";
import { useEnvironments } from "../../state/catalog";
import { useApi } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { Field } from "../ui/Field";
import { groupEnvironments, LOCATION_META } from "../terminal/environment";
import { cleanPath } from "../paths";
import { joinArgs, splitArgs } from "./args";

export interface ArtifactEditorProps {
  projectId: string;
  /** `null` registers a new artifact. */
  artifact: Artifact | null;
  /** Preselected environment for a new artifact (e.g. the active terminal's). */
  defaultEnvironmentId?: string;
  onSaved: (artifact: Artifact) => void;
  onClose: () => void;
}

interface FormState {
  name: string;
  path: string;
  environmentId: string;
  args: string;
  cwd: string;
  description: string;
}

function initialForm(artifact: Artifact | null, environmentId: string): FormState {
  return {
    name: artifact?.name ?? "",
    path: artifact?.path ?? "",
    environmentId: artifact?.environment_id ?? environmentId,
    args: artifact ? joinArgs(artifact.args) : "",
    cwd: artifact?.cwd ?? "",
    description: artifact?.description ?? "",
  };
}

/** Register / edit dialog for one artifact. */
export function ArtifactEditor({
  projectId,
  artifact,
  defaultEnvironmentId,
  onSaved,
  onClose,
}: ArtifactEditorProps) {
  const api = useApi();
  const environments = useEnvironments();
  const formId = useId();
  const firstAvailable = environments.data?.find((environment) => environment.available)?.id ?? "";
  const [form, setForm] = useState<FormState>(() =>
    initialForm(artifact, defaultEnvironmentId ?? firstAvailable),
  );
  const [submitted, setSubmitted] = useState(false);
  const [saving, setSaving] = useState(false);
  const [serverError, setServerError] = useState<unknown>(null);

  // The environment list may arrive after the dialog opened: preselect once it does.
  const environmentId = form.environmentId || (artifact ? "" : firstAvailable);

  const errors = {
    name: form.name.trim() ? null : "이름을 입력하세요.",
    path: cleanPath(form.path) ? null : "실행 파일 경로를 입력하세요.",
    environment: environmentId ? null : "실행 환경을 선택하세요.",
  };
  const hasErrors = Object.values(errors).some(Boolean);

  function update(patch: Partial<FormState>) {
    setForm((previous) => ({ ...previous, ...patch }));
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setSubmitted(true);
    if (hasErrors) return;
    const input: ArtifactInput = {
      name: form.name.trim(),
      path: cleanPath(form.path),
      environment_id: environmentId,
      args: splitArgs(form.args),
      cwd: cleanPath(form.cwd) || null,
      description: form.description.trim() || null,
    };
    setSaving(true);
    setServerError(null);
    try {
      const saved = artifact
        ? await api.updateArtifact(projectId, artifact.id, input)
        : await api.createArtifact(projectId, input);
      onSaved(saved);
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
        : "산출물을 실행할 셸과 위치입니다. 경로는 이 환경에서 해석됩니다.";

  return (
    <Dialog
      title={artifact ? "실행 파일 편집" : "실행 파일 등록"}
      description="빌드 결과물 같은 CLI 실행 파일을 등록해 두면 터미널에서 실행하거나 결과를 캡처할 수 있습니다."
      onClose={saving ? () => {} : onClose}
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
        <Field label="이름" error={submitted ? errors.name : null}>
          <input
            className="ss-input"
            value={form.name}
            onChange={(event) => update({ name: event.currentTarget.value })}
            placeholder="예: nvme-cli 빌드"
            autoComplete="off"
          />
        </Field>
        <Field label="실행 환경" error={submitted ? errors.environment : null} hint={environmentHint}>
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
        <Field
          label="경로"
          className="ss-field--wide"
          error={submitted ? errors.path : null}
          hint="절대 경로는 그대로, 구분자가 있거나 .으로 시작하는 상대 경로는 실행할 때 선택된 Workspace(worktree) 폴더 기준, 이름만 쓰면 PATH에서 찾습니다. WSL은 Windows 경로를 /mnt/…로 바꾸고, SSH는 원격 경로 그대로입니다. 예: build\release\tool.exe, ./out/tool"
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
        <Field
          label="작업 폴더"
          optional
          className="ss-field--wide"
          hint="결과 캡처와 새 터미널에 적용됩니다. 비워 두면 선택된 Workspace 폴더(SSH는 원격 로그인 폴더)입니다. 이미 열린 터미널에서는 그 터미널의 현재 폴더에서 실행합니다."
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
