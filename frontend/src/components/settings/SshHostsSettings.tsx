import { Download, KeyRound, KeySquare, Pencil, Plus, RotateCw, Server, Trash, X } from "lucide-react";
import { useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent, type RefObject } from "react";
import {
  errorMessage,
  type DiscoveredSshHost,
  type ShellFamily,
  type SshHost,
} from "../../api";
import { useStudioEvents } from "../../state/events";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Badge, EmptyState, InlineError } from "../ui/Feedback";
import { Button, IconButton } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";
import { useNotify } from "../ui/Toasts";
import { SettingsHeader, SettingsNotice, useDevStudio } from "./settingsCommon";
import {
  discoveredToInput,
  formValuesFromHost,
  isDiscoveredRegistered,
  REMOTE_SHELL_LABELS,
  sshDestination,
  toSshHostInput,
  validateSshHostForm,
  type SshHostFormErrors,
  type SshHostFormValues,
} from "./sshHostForm";

type Editing =
  | { mode: "create"; nameRef?: RefObject<HTMLInputElement | null> }
  | { mode: "edit"; hostId: string }
  | null;

export function SshHostsSettings({
  initialAddFormFocusRef,
  initialEditHostId,
}: {
  initialAddFormFocusRef?: RefObject<HTMLInputElement | null>;
  initialEditHostId?: string;
}) {
  const api = useApi();
  const notify = useNotify();
  const hosts = useResource("ssh-hosts", (signal) => api.listSshHosts(signal));
  useStudioEvents(["environments_changed"], hosts.reload);
  const [editing, setEditing] = useState<Editing>(
    initialAddFormFocusRef ? { mode: "create", nameRef: initialAddFormFocusRef }
      : initialEditHostId ? { mode: "edit", hostId: initialEditHostId } : null,
  );
  const [importOpen, setImportOpen] = useState(false);
  const [deleting, setDeleting] = useState<SshHost | null>(null);
  const [forgetting, setForgetting] = useState<SshHost | null>(null);
  const addButtonRef = useRef<HTMLButtonElement>(null);
  const restoreAddFocus = useRef(false);

  useLayoutEffect(() => {
    if (!restoreAddFocus.current) return;
    restoreAddFocus.current = false;
    addButtonRef.current?.focus();
  }, [editing]);

  const list = hosts.data ?? [];

  function finishEditing() {
    restoreAddFocus.current = true;
    setEditing(null);
  }

  return (
    <>
      <SettingsHeader
        title="SSH 호스트"
        description="등록한 호스트는 터미널의 + 메뉴에 SSH 실행 환경으로 나타납니다."
        actions={
          <>
            <Button
              size="sm"
              variant="ghost"
              icon={<Download size={13} aria-hidden />}
              aria-expanded={importOpen}
              onClick={() => setImportOpen((open) => !open)}
            >
              ~/.ssh/config에서 가져오기
            </Button>
            <Button
              ref={addButtonRef}
              size="sm"
              variant="primary"
              icon={<Plus size={13} aria-hidden />}
              disabled={editing?.mode === "create"}
              onClick={() => setEditing({ mode: "create" })}
            >
              호스트 추가
            </Button>
          </>
        }
      />

      <SettingsNotice icon={<KeyRound size={14} aria-hidden />}>
        Windows에서 직접 연결하는 SSH 터미널에 로그인할 때 비밀번호를 저장할 수 있습니다.
      </SettingsNotice>

      {importOpen && (
        <DiscoveredHosts
          registered={list}
          onAdded={(host) => {
            hosts.reload();
            notify.info(`SSH 호스트 '${host.name}'을(를) 추가했습니다.`);
          }}
          onClose={() => setImportOpen(false)}
        />
      )}

      {editing?.mode === "create" && (
        <div className="ss-settings-card ss-settings-card--padded">
          <SshHostForm
            nameRef={editing.nameRef}
            onCancel={finishEditing}
            onSubmit={async (values) => {
              const host = await api.createSshHost(toSshHostInput(values));
              hosts.reload();
              notify.info(`SSH 호스트 '${host.name}'을(를) 추가했습니다.`);
              finishEditing();
            }}
          />
        </div>
      )}

      {hosts.status === "loading" && <LoadingBlock>SSH 호스트를 불러오는 중…</LoadingBlock>}
      {hosts.status === "error" && (
        <InlineError title="SSH 호스트를 불러오지 못했습니다" error={hosts.error} onRetry={hosts.reload} />
      )}
      {hosts.status === "ready" && hosts.error !== null && (
        <InlineError title="목록을 새로 고치지 못했습니다" error={hosts.error} onRetry={hosts.reload} />
      )}
      {hosts.status === "ready" && list.length === 0 && editing?.mode !== "create" && (
        <EmptyState
          compact
          icon={<Server size={18} aria-hidden />}
          title="등록된 SSH 호스트가 없습니다"
          description="호스트를 추가하거나 ~/.ssh/config에서 가져오세요."
        />
      )}
      {list.length > 0 && (
        <ul className="ss-settings-card ss-settings-list" aria-label="SSH 호스트 목록">
          {list.map((host) =>
            editing?.mode === "edit" && editing.hostId === host.id ? (
              <li key={host.id} className="ss-settings-list__form">
                <SshHostForm
                  initial={host}
                  onCancel={finishEditing}
                  onSubmit={async (values) => {
                    await api.updateSshHost(host.id, toSshHostInput(values));
                    hosts.reload();
                    notify.info(`SSH 호스트 '${values.name.trim()}'을(를) 저장했습니다.`);
                    finishEditing();
                  }}
                />
              </li>
            ) : (
              <li key={host.id} className="ss-settings-row">
                <div className="ss-settings-row__main">
                  <div className="ss-settings-row__title">
                    <span className="ss-truncate">{host.name}</span>
                    <Badge tone="neutral">{REMOTE_SHELL_LABELS[host.remote_shell]}</Badge>
                  </div>
                  <div className="ss-settings-row__meta ss-mono ss-truncate" title={sshDestination(host)}>
                    {sshDestination(host)}
                  </div>
                  {host.identity_file && (
                    <div className="ss-settings-row__meta ss-truncate" title={host.identity_file}>
                      <KeyRound size={11} aria-hidden /> <span className="ss-mono">{host.identity_file}</span>
                    </div>
                  )}
                </div>
                <div className="ss-settings-row__actions">
                  {host.password_saved && <IconButton
                    size="sm"
                    label={`${host.name} 저장된 비밀번호 지우기`}
                    icon={<KeySquare size={13} aria-hidden />}
                    onClick={() => setForgetting(host)}
                  />}
                  <IconButton
                    size="sm"
                    label={`${host.name} 편집`}
                    icon={<Pencil size={13} aria-hidden />}
                    onClick={() => setEditing({ mode: "edit", hostId: host.id })}
                  />
                  <IconButton
                    size="sm"
                    tone="danger"
                    label={`${host.name} 삭제`}
                    icon={<Trash size={13} aria-hidden />}
                    onClick={() => setDeleting(host)}
                  />
                </div>
              </li>
            ),
          )}
        </ul>
      )}

      {forgetting && <ConfirmDialog
        title="SSH 비밀번호 지우기"
        confirmLabel="비밀번호 지우기"
        message={<p>{forgetting.name}의 저장된 비밀번호를 지울까요?</p>}
        onConfirm={async () => {
          await api.forgetSshPassword(forgetting.id);
          hosts.reload();
        }}
        onClose={() => setForgetting(null)}
      />}

      {deleting && (
        <ConfirmDialog
          title="SSH 호스트 삭제"
          tone="danger"
          confirmLabel="삭제"
          message={
            <>
              <strong>{deleting.name}</strong> ({sshDestination(deleting)}) 등록을 삭제합니다.
              <br />
              ~/.ssh/config와 키 파일은 변경되지 않습니다.
            </>
          }
          onConfirm={async () => {
            await api.deleteSshHost(deleting.id);
            hosts.reload();
            notify.info(`SSH 호스트 '${deleting.name}'을(를) 삭제했습니다.`);
          }}
          onClose={() => setDeleting(null)}
        />
      )}
    </>
  );
}

interface SshHostFormProps {
  initial?: SshHost;
  nameRef?: RefObject<HTMLInputElement | null>;
  onCancel: () => void;
  /** May reject; the server's message is shown under the form. */
  onSubmit: (values: SshHostFormValues) => Promise<void>;
}

function SshHostForm({ initial, nameRef, onCancel, onSubmit }: SshHostFormProps) {
  const dev = useDevStudio();
  const [values, setValues] = useState(() => formValuesFromHost(initial));
  const [errors, setErrors] = useState<SshHostFormErrors>({});
  const [attempted, setAttempted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [submitError, setSubmitError] = useState<unknown>(null);

  function change<K extends keyof SshHostFormValues>(key: K, value: SshHostFormValues[K]) {
    const next = { ...values, [key]: value };
    setValues(next);
    if (attempted) setErrors(validateSshHostForm(next));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setAttempted(true);
    const found = validateSshHostForm(values);
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    setBusy(true);
    setSubmitError(null);
    try {
      await onSubmit(values);
    } catch (error) {
      setSubmitError(error);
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
      className="ss-settings-ssh-form"
      onSubmit={(event) => void submit(event)}
      onKeyDown={handleKeyDown}
      noValidate
      aria-label={initial ? `${initial.name} 편집` : "새 SSH 호스트"}
    >
      <div className="ss-settings-ssh-form__grid">
        <Field label="이름" error={errors.name}>
          <input
            ref={nameRef}
            className="ss-input"
            value={values.name}
            onChange={(event) => change("name", event.currentTarget.value)}
            placeholder="lab-server"
            autoFocus={!nameRef}
            autoComplete="off"
          />
        </Field>
        <Field label="호스트" error={errors.host}>
          <input
            className="ss-input ss-input--mono"
            value={values.host}
            onChange={(event) => change("host", event.currentTarget.value)}
            placeholder="192.168.0.10"
            autoComplete="off"
            spellCheck={false}
          />
        </Field>
        <Field label="포트" error={errors.port}>
          <input
            className="ss-input ss-input--mono"
            value={values.port}
            onChange={(event) => change("port", event.currentTarget.value)}
            inputMode="numeric"
            autoComplete="off"
          />
        </Field>
        <Field label="사용자" optional error={errors.user}>
          <input
            className="ss-input ss-input--mono"
            value={values.user}
            onChange={(event) => change("user", event.currentTarget.value)}
            placeholder="ssh 기본값"
            autoComplete="off"
            spellCheck={false}
          />
        </Field>
        <Field label="원격 셸" className="ss-settings-ssh-form__shell" hint="공유 터미널에서 명령을 실행할 때 쓸 셸 문법입니다.">
          <select
            className="ss-select"
            value={values.remote_shell}
            onChange={(event) => change("remote_shell", event.currentTarget.value as ShellFamily)}
          >
            {(Object.keys(REMOTE_SHELL_LABELS) as ShellFamily[]).map((shell) => (
              <option key={shell} value={shell}>
                {REMOTE_SHELL_LABELS[shell]}
              </option>
            ))}
          </select>
        </Field>
        <Field label="로그인 방식" className="ss-settings-ssh-form__wide"
          hint={values.loginMode === "shared"
            ? "SSH 별칭도 실제 주소와 사용자로 직접 연결합니다. 로그인한 탭을 열어 두면 에이전트의 비대화형 명령과 POSIX 파일 전송도 같은 연결을 사용합니다."
            : values.loginMode === "openssh"
              ? `시스템 OpenSSH 설정을 사용합니다.${dev ? "" : " 디스크와 VM은 별도로 인증합니다."} 비대화형 명령과 파일 전송에는 공개 키 인증이 필요합니다.`
              : `이미 확인한 호스트로 직접 접속하면 한 번의 로그인으로 비대화형 명령 실행${dev ? "과" : ", 디스크 조회, 가상 머신 관리,"} POSIX 파일 전송을 할 수 있습니다.`}>
          <select className="ss-select" value={values.loginMode}
            onChange={(event) => change("loginMode", event.currentTarget.value as SshHostFormValues["loginMode"])}>
            <option value="auto">자동 (권장)</option>
            <option value="openssh">기본 OpenSSH</option>
            <option value="shared">직접 연결만 사용</option>
          </select>
        </Field>
        <Field label="키 파일" optional className="ss-settings-ssh-form__wide" hint="비워 두면 ssh 기본 키와 ~/.ssh/config 설정을 사용합니다.">
          <input
            className="ss-input ss-input--mono"
            value={values.identity_file}
            onChange={(event) => change("identity_file", event.currentTarget.value)}
            placeholder="~/.ssh/id_ed25519"
            autoComplete="off"
            spellCheck={false}
          />
        </Field>
      </div>
      {submitError !== null && (
        <p className="ss-field__error" role="alert">
          {errorMessage(submitError)}
        </p>
      )}
      <div className="ss-settings-ssh-form__actions">
        <Button variant="ghost" size="sm" onClick={onCancel} disabled={busy}>
          취소
        </Button>
        <Button type="submit" variant="primary" size="sm" busy={busy}>
          {initial ? "저장" : "추가"}
        </Button>
      </div>
    </form>
  );
}

interface DiscoveredHostsProps {
  registered: readonly SshHost[];
  onAdded: (host: SshHost) => void;
  onClose: () => void;
}

function discoveredKey(entry: DiscoveredSshHost, index: number): string {
  return `${index}:${entry.name}`;
}

/** `~/.ssh/config` Host entries, each addable once. */
function DiscoveredHosts({ registered, onAdded, onClose }: DiscoveredHostsProps) {
  const api = useApi();
  const discovered = useResource("ssh-discovered", (signal) => api.listDiscoveredSshHosts(signal));
  const [adding, setAdding] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, unknown>>({});

  async function add(entry: DiscoveredSshHost, key: string) {
    setAdding(key);
    setErrors((previous) => ({ ...previous, [key]: null }));
    try {
      const host = await api.createSshHost(discoveredToInput(entry));
      onAdded(host);
    } catch (error) {
      setErrors((previous) => ({ ...previous, [key]: error }));
    } finally {
      setAdding(null);
    }
  }

  const entries = discovered.data ?? [];

  return (
    <section className="ss-settings-card ss-settings-import" aria-label="~/.ssh/config의 Host 항목">
      <header className="ss-settings-import__head">
        <span className="ss-settings-import__title">~/.ssh/config의 Host 항목</span>
        <IconButton
          size="sm"
          label="다시 읽기"
          icon={<RotateCw size={13} aria-hidden />}
          onClick={discovered.reload}
        />
        <IconButton size="sm" label="가져오기 닫기" icon={<X size={13} aria-hidden />} onClick={onClose} />
      </header>
      {discovered.status === "loading" && <LoadingBlock>~/.ssh/config를 읽는 중…</LoadingBlock>}
      {discovered.status === "error" && (
        <InlineError title="~/.ssh/config를 읽지 못했습니다" error={discovered.error} onRetry={discovered.reload} />
      )}
      {discovered.status === "ready" && entries.length === 0 && (
        <p className="ss-settings-import__empty">~/.ssh/config에 가져올 Host 항목이 없습니다.</p>
      )}
      {entries.length > 0 && (
        <ul className="ss-settings-list">
          {entries.map((entry, index) => {
            const key = discoveredKey(entry, index);
            const isRegistered = isDiscoveredRegistered(entry, registered);
            const error = errors[key];
            return (
              <li key={key} className="ss-settings-row">
                <div className="ss-settings-row__main">
                  <div className="ss-settings-row__title">
                    <span className="ss-truncate">{entry.name}</span>
                  </div>
                  <div
                    className="ss-settings-row__meta ss-mono ss-truncate"
                    title="별칭으로 등록해 ssh가 ~/.ssh/config의 설정(ProxyJump 등)을 그대로 씁니다"
                  >
                    {sshDestination(entry)}
                    {entry.hostname && entry.hostname !== entry.host && ` → ${entry.hostname}`}
                  </div>
                  {entry.identity_file && (
                    <div className="ss-settings-row__meta ss-truncate" title={entry.identity_file}>
                      <KeyRound size={11} aria-hidden /> <span className="ss-mono">{entry.identity_file}</span>
                    </div>
                  )}
                  {error !== null && error !== undefined && (
                    <p className="ss-field__error" role="alert">
                      {errorMessage(error)}
                    </p>
                  )}
                </div>
                <div className="ss-settings-row__actions">
                  {isRegistered ? (
                    <Badge tone="subtle">등록됨</Badge>
                  ) : (
                    <Button
                      size="sm"
                      variant="secondary"
                      icon={<Plus size={12} aria-hidden />}
                      busy={adding === key}
                      disabled={adding !== null && adding !== key}
                      aria-label={`${entry.name} 추가`}
                      onClick={() => void add(entry, key)}
                    >
                      추가
                    </Button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
