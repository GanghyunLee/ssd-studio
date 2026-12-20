import { Cpu, Pencil, Plus, Trash } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react";
import { ApiError, errorMessage, type AgentProvider, type LocalLLMServerType } from "../../api";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button, IconButton } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { Badge, EmptyState, InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";
import { useNotify } from "../ui/Toasts";
import {
  initialLocalLLMForm,
  localProviders,
  SERVER_TYPES,
  toLocalLLMInput,
  validateLocalLLMForm,
  withServerType,
  type LocalLLMFormErrors,
  type LocalLLMFormValues,
} from "./localLlmForm";

/** Editing is tied to the file (`local_llm_id`): error entries' list ids (`managed-N`) can shift. */
type Editing = { mode: "create" } | { mode: "edit"; fileId: string } | null;

/** Where focus goes once the list has re-rendered: an item's 편집 button, or "Local LLM 추가". */
type FocusTarget = { kind: "add" } | { kind: "edit"; fileId: string };

const EXAMPLE_HINT = "agent-loom의 examples/local-llm.example.yaml";

/**
 * Local LLMs in Settings → Provider: the ones added here (`<data>/local-llms/<id>.yaml`) can be
 * edited and deleted; `providers.yaml` `local` entries are listed read-only.
 */
export function LocalLLMsSettings({ providers, onChanged }: { providers: readonly AgentProvider[]; onChanged: () => void }) {
  const api = useApi();
  const notify = useNotify();
  const headingId = useId();
  const [editing, setEditing] = useState<Editing>(null);
  const [deleting, setDeleting] = useState<{ provider: AgentProvider; fileId: string } | null>(null);
  const addButtonRef = useRef<HTMLButtonElement>(null);
  const editButtons = useRef(new Map<string, HTMLButtonElement>());
  const pendingFocus = useRef<FocusTarget | null>(null);
  const { managed, fromFile } = localProviders(providers);
  const empty = managed.length === 0 && fromFile.length === 0;
  // While the add form or an editor is open, the other entry points would replace it and drop
  // unsaved input; they come back (and take the focus, see below) once it is saved or cancelled.
  const open = editing !== null;

  // The control that had focus is gone (form, editor, deleted row) or was disabled, so focus
  // moves only after the re-render. A passive effect runs after the delete dialog's own focus
  // restore (its cleanup), so it wins over the deleted row's button.
  useEffect(() => {
    const target = pendingFocus.current;
    if (target === null) return;
    pendingFocus.current = null;
    const button = target.kind === "edit" ? editButtons.current.get(target.fileId) : undefined;
    (button ?? addButtonRef.current)?.focus();
  });

  // The edited file went away in a reload (deleted or renamed elsewhere): its editor is no longer
  // rendered, so close it too, or every entry point would stay disabled. Focus moves to "Local LLM
  // 추가" only when it was lost with the editor.
  const editedGone =
    editing?.mode === "edit" && !managed.some((provider) => provider.local_llm_id === editing.fileId);
  useEffect(() => {
    if (!editedGone) return;
    const active = document.activeElement;
    if (!active || active === document.body) pendingFocus.current = { kind: "add" };
    setEditing(null);
  }, [editedGone]);

  function finishEditing(target: FocusTarget) {
    pendingFocus.current = target;
    setEditing(null);
  }

  /** After deleting `fileId`: the next item's 편집 button, else the previous one, else "Local LLM 추가". */
  function focusAfterDelete(fileId: string): FocusTarget {
    const ids = managed.flatMap((provider) => (provider.local_llm_id ? [provider.local_llm_id] : []));
    const index = ids.indexOf(fileId);
    const neighbour = index < 0 ? undefined : (ids[index + 1] ?? ids[index - 1]);
    return neighbour ? { kind: "edit", fileId: neighbour } : { kind: "add" };
  }

  return (
    <section className="ss-settings-group" aria-labelledby={headingId}>
      <div className="ss-settings-group__head">
        <h4 id={headingId} className="ss-settings-group__title">
          Local LLM
        </h4>
        <Button
          ref={addButtonRef}
          size="sm"
          variant="primary"
          icon={<Plus size={13} aria-hidden />}
          disabled={open}
          onClick={() => setEditing({ mode: "create" })}
        >
          Local LLM 추가
        </Button>
      </div>

      {editing?.mode === "create" && (
        <div className="ss-settings-card ss-settings-card--padded">
          <LocalLLMForm
            onCancel={() => finishEditing({ kind: "add" })}
            onSubmit={async (values) => {
              const created = await api.createLocalLLM(toLocalLLMInput(values));
              onChanged();
              notify.info(`Local LLM '${values.label.trim()}'을(를) 추가했습니다. (id: ${created.id})`);
              finishEditing({ kind: "add" });
            }}
          />
        </div>
      )}

      {empty && editing?.mode !== "create" && (
        <EmptyState
          compact
          icon={<Cpu size={18} aria-hidden />}
          title="추가한 Local LLM이 없습니다"
          description="Ollama, llama.cpp, LM Studio처럼 OpenAI 호환 API를 제공하는 로컬 서버를 추가하세요."
        />
      )}

      {!empty && (
        <ul className="ss-settings-card ss-settings-list" aria-label="Local LLM 목록">
          {managed.map((provider) => {
            const fileId = provider.local_llm_id ?? null;
            // Keyed by file: an entry that turns valid (`managed-N` → its id) keeps its row and button.
            const key = fileId !== null ? `file:${fileId}` : provider.id;
            if (editing?.mode === "edit" && fileId !== null && editing.fileId === fileId) {
              return (
                <li key={key} className="ss-settings-list__form">
                  <LocalLLMEditor
                    key={fileId}
                    localLlmId={fileId}
                    label={provider.label}
                    onCancel={() => finishEditing({ kind: "edit", fileId })}
                    onSaved={() => {
                      onChanged();
                      notify.info(`Local LLM '${provider.label}'의 설정을 저장했습니다.`);
                      finishEditing({ kind: "edit", fileId });
                    }}
                  />
                </li>
              );
            }
            return (
              <li key={key} className="ss-settings-row" data-unavailable={!provider.available || undefined}>
                <ProviderSummary provider={provider} />
                <div className="ss-settings-row__actions">
                  <AvailabilityBadge provider={provider} />
                  {fileId && (
                    <>
                      <IconButton
                        ref={(button) => {
                          if (button) editButtons.current.set(fileId, button);
                          else editButtons.current.delete(fileId);
                        }}
                        size="sm"
                        label={`${provider.label} 편집`}
                        icon={<Pencil size={13} aria-hidden />}
                        disabled={open}
                        onClick={() => setEditing({ mode: "edit", fileId })}
                      />
                      <IconButton
                        size="sm"
                        tone="danger"
                        label={`${provider.label} 삭제`}
                        icon={<Trash size={13} aria-hidden />}
                        disabled={open}
                        onClick={() => setDeleting({ provider, fileId })}
                      />
                    </>
                  )}
                </div>
              </li>
            );
          })}
          {fromFile.map((provider) => (
            <li key={provider.id} className="ss-settings-row" data-unavailable={!provider.available || undefined}>
              <ProviderSummary provider={provider} badge={<Badge tone="subtle">providers.yaml에서 관리</Badge>} />
              <div className="ss-settings-row__actions">
                <AvailabilityBadge provider={provider} />
              </div>
            </li>
          ))}
        </ul>
      )}

      {deleting && (
        <DeleteLocalLLM
          provider={deleting.provider}
          fileId={deleting.fileId}
          onDeleted={onChanged}
          onClose={(deleted) => {
            // Cancelled: the dialog returns focus to the 삭제 button itself.
            if (deleted) pendingFocus.current = focusAfterDelete(deleting.fileId);
            setDeleting(null);
          }}
        />
      )}
    </section>
  );
}

function DeleteLocalLLM({
  provider,
  fileId,
  onDeleted,
  onClose,
}: {
  provider: AgentProvider;
  /** `local_llm_id` of the file to delete (never the list id). */
  fileId: string;
  onDeleted: () => void;
  onClose: (deleted: boolean) => void;
}) {
  const api = useApi();
  const notify = useNotify();
  const deleted = useRef(false);
  return (
    <ConfirmDialog
      title="Local LLM 삭제"
      tone="danger"
      confirmLabel="삭제"
      message={
        <>
          <strong>{provider.label}</strong> ({fileId}) 설정 파일을 삭제합니다.
          <br />이 Provider로 나눈 대화 기록은 지우지 않습니다. 나중에 같은 id를 직접 적어 다시 추가하면 그 대화를
          이어 가며, 이전 대화 내용이 그때 설정한 서버로 보내집니다.
        </>
      }
      onConfirm={async () => {
        await api.deleteLocalLLM(fileId);
        deleted.current = true;
        onDeleted();
        notify.info(`Local LLM '${provider.label}'을(를) 삭제했습니다.`);
      }}
      onClose={() => onClose(deleted.current)}
    />
  );
}

function ProviderSummary({ provider, badge }: { provider: AgentProvider; badge?: ReactNode }) {
  return (
    <div className="ss-settings-row__main">
      <div className="ss-settings-row__title">
        <span className="ss-truncate">{provider.label}</span>
        {badge}
      </div>
      <div className="ss-settings-row__meta">
        <span className="ss-mono">{provider.id}</span>
      </div>
      {!provider.available && provider.reason && <div className="ss-settings-row__reason">{provider.reason}</div>}
    </div>
  );
}

export function AvailabilityBadge({ provider }: { provider: AgentProvider }) {
  return provider.available ? <Badge tone="success">사용 가능</Badge> : <Badge tone="danger">사용 불가</Badge>;
}

interface LocalLLMFormProps {
  onCancel: () => void;
  /** May reject; a 409 is shown on the id field, anything else under the form. */
  onSubmit: (values: LocalLLMFormValues) => Promise<void>;
}

function LocalLLMForm({ onCancel, onSubmit }: LocalLLMFormProps) {
  const [values, setValues] = useState(initialLocalLLMForm);
  const [errors, setErrors] = useState<LocalLLMFormErrors>({});
  const [attempted, setAttempted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [submitError, setSubmitError] = useState<unknown>(null);
  const idRef = useRef<HTMLInputElement>(null);
  const submitRef = useRef<HTMLButtonElement>(null);
  const refocusSubmit = useRef(false);

  // `busy` disabled the focused 추가 button; give focus back once it is enabled again.
  useEffect(() => {
    if (busy || !refocusSubmit.current) return;
    refocusSubmit.current = false;
    submitRef.current?.focus();
  }, [busy]);

  function update(next: LocalLLMFormValues) {
    setValues(next);
    if (attempted) setErrors(validateLocalLLMForm(next));
  }

  function change<K extends keyof LocalLLMFormValues>(key: K, value: LocalLLMFormValues[K]) {
    update({ ...values, [key]: value });
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setAttempted(true);
    const found = validateLocalLLMForm(values);
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    setBusy(true);
    setSubmitError(null);
    try {
      await onSubmit(values);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setErrors({ id: error.message });
        idRef.current?.focus();
      } else {
        setSubmitError(error);
        refocusSubmit.current = true;
      }
      setBusy(false);
    }
  }

  function handleKeyDown(event: KeyboardEvent<HTMLFormElement>) {
    // Escape cancels the form instead of closing the whole settings dialog.
    if (event.key === "Escape" && !busy) {
      event.stopPropagation();
      onCancel();
    }
  }

  return (
    <form
      className="ss-settings-llm-form"
      onSubmit={(event) => void submit(event)}
      onKeyDown={handleKeyDown}
      noValidate
      aria-label="새 Local LLM"
    >
      <div className="ss-settings-llm-form__grid">
        <Field label="이름" error={errors.label}>
          <input
            className="ss-input"
            value={values.label}
            onChange={(event) => change("label", event.currentTarget.value)}
            placeholder="사내 Ollama"
            autoFocus
            autoComplete="off"
          />
        </Field>
        <Field label="서버 종류">
          <select
            className="ss-select"
            value={values.server_type}
            onChange={(event) => update(withServerType(values, event.currentTarget.value as LocalLLMServerType))}
          >
            {SERVER_TYPES.map((type) => (
              <option key={type.value} value={type.value}>
                {type.label}
              </option>
            ))}
          </select>
        </Field>
        <Field
          label="서버 주소"
          className="ss-settings-llm-form__wide"
          hint="OpenAI 호환 API의 기본 주소(보통 /v1로 끝납니다). 서버 종류를 고르면 기본 주소가 채워집니다."
          error={errors.base_url}
        >
          <input
            className="ss-input ss-input--mono"
            value={values.base_url}
            onChange={(event) => change("base_url", event.currentTarget.value)}
            autoComplete="off"
            spellCheck={false}
          />
        </Field>
        <Field
          label="모델"
          className="ss-settings-llm-form__wide"
          hint="서버에 있는 모델 id를 한 줄에 하나씩 적습니다. 첫 모델이 기본 모델입니다."
          error={errors.models}
        >
          <textarea
            className="ss-textarea ss-input--mono"
            value={values.models}
            onChange={(event) => change("models", event.currentTarget.value)}
            placeholder={"qwen3:8b\nllama3.2:3b"}
            rows={3}
            spellCheck={false}
          />
        </Field>
        <Field
          label="컨텍스트 길이"
          optional
          hint="모든 모델에 적용합니다. 서버에서 조회하지 못할 때 쓰는 한도입니다."
          error={errors.context_window}
        >
          <input
            className="ss-input ss-input--mono"
            value={values.context_window}
            onChange={(event) => change("context_window", event.currentTarget.value)}
            placeholder="8192"
            inputMode="numeric"
            autoComplete="off"
          />
        </Field>
        <Field
          label="API 키 환경 변수"
          optional
          hint="키가 필요한 서버만. 키 값이 아니라 환경 변수 이름을 적습니다."
          error={errors.api_key_env}
        >
          <input
            className="ss-input ss-input--mono"
            value={values.api_key_env}
            onChange={(event) => change("api_key_env", event.currentTarget.value)}
            placeholder="MY_LLM_KEY"
            autoComplete="off"
            spellCheck={false}
          />
        </Field>
        <Field
          label="id"
          optional
          className="ss-settings-llm-form__wide"
          hint="비워 두면 이름에서 만듭니다(지운 Local LLM의 대화 기록이 남은 id는 피합니다). 대화 기록은 id별로 저장됩니다."
          error={errors.id}
        >
          <input
            ref={idRef}
            className="ss-input ss-input--mono"
            value={values.id}
            onChange={(event) => change("id", event.currentTarget.value)}
            placeholder="lab-ollama"
            autoComplete="off"
            spellCheck={false}
          />
        </Field>
      </div>
      <p className="ss-settings-llm-form__note">
        추가하면 {EXAMPLE_HINT}과 같은 형식의 YAML 파일이 만들어집니다. 추론 모델 설정처럼 더 자세한 값은 추가한 뒤
        편집에서 고칩니다.
      </p>
      {submitError !== null && (
        <p className="ss-field__error" role="alert">
          {errorMessage(submitError)}
        </p>
      )}
      <div className="ss-settings-llm-form__actions">
        <Button variant="ghost" size="sm" onClick={onCancel} disabled={busy}>
          취소
        </Button>
        <Button ref={submitRef} type="submit" variant="primary" size="sm" busy={busy}>
          추가
        </Button>
      </div>
    </form>
  );
}

interface LocalLLMEditorProps {
  localLlmId: string;
  label: string;
  onCancel: () => void;
  onSaved: () => void;
}

/** Raw YAML editor for one managed file. The server validates before replacing it. */
function LocalLLMEditor({ localLlmId, label, onCancel, onSaved }: LocalLLMEditorProps) {
  const api = useApi();
  const file = useResource(`local-llm:${localLlmId}`, (signal) => api.getLocalLLM(localLlmId, signal));
  const [text, setText] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [saveError, setSaveError] = useState<unknown>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const shown = text ?? file.data?.text ?? "";

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setSaveError(null);
    try {
      await api.updateLocalLLM(localLlmId, shown);
      onSaved();
    } catch (error) {
      setSaveError(error);
      setBusy(false);
      // The error is shown on the YAML field; `busy` had disabled the focused 저장 button.
      textareaRef.current?.focus();
    }
  }

  function handleKeyDown(event: KeyboardEvent<HTMLFormElement>) {
    if (event.key === "Escape" && !busy) {
      event.stopPropagation();
      onCancel();
    }
  }

  return (
    <form
      className="ss-settings-llm-form"
      onSubmit={(event) => void save(event)}
      onKeyDown={handleKeyDown}
      noValidate
      aria-label={`${label} 편집`}
    >
      <div className="ss-settings-llm-form__head">
        <h5 className="ss-settings-llm-form__title">
          <span className="ss-truncate">{label}</span>
          <span className="ss-settings-llm-form__id ss-mono">{localLlmId}</span>
        </h5>
        {file.data && <p className="ss-settings-llm-form__path ss-mono">{file.data.path}</p>}
      </div>
      {file.status === "loading" && <LoadingBlock>설정 파일을 불러오는 중…</LoadingBlock>}
      {file.status === "error" && (
        <InlineError title="설정 파일을 불러오지 못했습니다" error={file.error} onRetry={file.reload} />
      )}
      {file.data && (
        <Field
          label="YAML"
          hint={`형식은 ${EXAMPLE_HINT}과 같습니다. API 키 값은 적지 말고 api_key_env에 환경 변수 이름만 적습니다.`}
          error={saveError !== null ? errorMessage(saveError) : undefined}
        >
          <textarea
            ref={textareaRef}
            className="ss-textarea ss-input--mono ss-settings-yaml"
            value={shown}
            onChange={(event) => setText(event.currentTarget.value)}
            rows={16}
            spellCheck={false}
            autoFocus
          />
        </Field>
      )}
      <div className="ss-settings-llm-form__actions">
        <Button variant="ghost" size="sm" onClick={onCancel} disabled={busy}>
          취소
        </Button>
        <Button type="submit" variant="primary" size="sm" busy={busy} disabled={!file.data}>
          저장
        </Button>
      </div>
    </form>
  );
}
