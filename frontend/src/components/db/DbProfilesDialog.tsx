import { Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useEffect, useId, useState, type FormEvent } from "react";
import type { DbProfile, DbSource } from "../../api/studio";
import { useStudioDeps } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { ConfirmDialog, Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { dbEngineName, DbSourceDialog } from "./DbSourceDialog";

export function DbProfilesDialog({ sources, initialId, initialEdit, onClose, onConnected, onInvalidate }: {
  sources: DbSource[];
  initialId: string | null;
  initialEdit?: boolean;
  onClose: () => void;
  onConnected: (source: DbSource) => void;
  onInvalidate: (profileId: string) => void;
}) {
  const { api } = useStudioDeps();
  const [profiles, setProfiles] = useState<DbProfile[] | null>(null);
  const [generation, setGeneration] = useState(0);
  const [selected, setSelected] = useState(initialId);
  const [action, setAction] = useState<"new" | "edit" | "editSelected" | "delete" | "forget" | null>(
    initialEdit ? "editSelected" : null,
  );
  const [connecting, setConnecting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const formId = useId();
  const profile = profiles?.find(({ id }) => id === selected) ?? profiles?.[0];
  const connected = profile && sources.some(({ profile_id }) => profile_id === profile.id);

  useEffect(() => {
    const controller = new AbortController();
    api.listDbProfiles(controller.signal).then((items) => {
      if (!controller.signal.aborted) setProfiles(items);
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setError(failure);
    });
    return () => controller.abort();
  }, [api, generation]);

  function refresh() {
    setError(null);
    setProfiles(null);
    setGeneration((current) => current + 1);
  }

  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!profile || connecting) return;
    const field = event.currentTarget.elements.namedItem("password");
    const password = field instanceof HTMLInputElement ? field.value : undefined;
    if (field instanceof HTMLInputElement) field.value = "";
    const save = event.currentTarget.elements.namedItem("save");
    const savePassword = save instanceof HTMLInputElement && save.checked;
    if (save instanceof HTMLInputElement) save.checked = false;
    setConnecting(true);
    setError(null);
    try {
      onConnected(await api.connectDbProfile(profile, password, savePassword));
    } catch (failure) {
      setError(failure);
      setConnecting(false);
    }
  }

  function show(next: typeof action) {
    setError(null);
    setAction(next);
  }

  if (profiles && (action === "new" || action === "edit" || action === "editSelected")) {
    if (action === "editSelected" && profile?.id !== selected) {
      return <Dialog title="프로필 편집" onClose={onClose}>
        연결 프로필이 삭제되었습니다. 소스 목록을 새로 고치세요.
      </Dialog>;
    }
    const editing = action === "new" ? null : profile ?? null;
    return <DbSourceDialog profile={editing} onClose={action === "editSelected" ? onClose : () => show(null)} onSaved={(saved) => {
      setProfiles(editing ? profiles.map((item) => item.id === saved.id ? saved : item) : [...profiles, saved]);
      if (editing && editing.revision !== saved.revision) onInvalidate(saved.id);
      setSelected(saved.id);
      show(null);
    }} />;
  }

  if (profiles && profile && action === "delete") {
    return <ConfirmDialog title="연결 프로필 삭제" tone="danger" confirmLabel="프로필 삭제"
      message={<p>{profile.name} 프로필을 삭제할까요? 기존 연결, 미실행 SQL 초안, 저장된 비밀번호도 사라집니다.</p>}
      onClose={() => show(null)} onConfirm={async () => {
        await api.deleteDbProfile(profile);
        setProfiles(profiles.filter(({ id }) => id !== profile.id));
        onInvalidate(profile.id);
      }} />;
  }

  if (profiles && profile && action === "forget") {
    return <ConfirmDialog title="저장된 비밀번호 삭제" tone="danger" confirmLabel="비밀번호 삭제"
      message={<p>Windows 자격 증명 관리자에서 {profile.name}의 비밀번호를 삭제할까요? 현재 연결과 프로필은 유지됩니다.</p>}
      onClose={() => show(null)} onConfirm={async () => {
        await api.deleteDbCredential(profile);
        setProfiles(profiles.map((item) => item.id === profile.id ? { ...item, credential_status: "empty" } : item));
      }} />;
  }

  return (
    <Dialog title="연결 프로필" onClose={() => { if (!connecting) onClose(); }}
      description="조회 전용 계정을 사용하세요. 비밀번호는 저장을 선택한 경우에만 Windows 자격 증명 관리자에 보관합니다."
      footer={<>
        <Button variant="ghost" disabled={connecting} onClick={onClose}>취소</Button>
        {profile && <Button variant="primary" type="submit" form={formId} busy={connecting}>
          {connected ? "다시 연결" : "연결"}
        </Button>}
      </>}>
      {!profiles && error === null && <p role="status">프로필 불러오는 중…</p>}
      {profiles && <form className="ss-db-profiles" id={formId} autoComplete="off" onSubmit={(event) => void connect(event)}>
        <div className="ss-db__toolbar-actions">
          {profile ? <select aria-label="저장된 프로필" className="ss-select" disabled={connecting}
            value={profile.id} onChange={(event) => { setSelected(event.target.value); setError(null); }}>
            {profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {dbEngineName[item.engine]}</option>)}
          </select> : <span className="ss-db__hint">저장된 프로필이 없습니다.</span>}
          <Button size="sm" disabled={connecting} onClick={refresh} aria-label="프로필 목록 새로 고침"
            icon={<RefreshCw size={14} aria-hidden />} />
          <Button size="sm" icon={<Plus size={14} aria-hidden />} disabled={connecting}
            onClick={() => show("new")}>새 프로필</Button>
        </div>
        {profile && <>
          <div className="ss-db__toolbar-actions">
            <span className="ss-db__hint">{profile.username} @ {profile.host}:{profile.port}
              {" / "}{profile.database} · {profile.engine === "oracle"
                ? `${profile.oracle_sid ? "SID" : "서비스 이름"} · ${profile.tls ? "TCPS" : "TCP"}`
                : profile.tls ? "TLS 사용" : "TLS 미사용"}</span>
            <Button size="sm" icon={<Pencil size={14} aria-hidden />} disabled={connecting}
              onClick={() => show("edit")}>편집</Button>
            <Button size="sm" icon={<Trash2 size={14} aria-hidden />} disabled={connecting}
              onClick={() => show("delete")}>삭제</Button>
          </div>
          <DbCredentials key={profile.id} status={profile.credential_status} disabled={connecting}
            onForget={() => show("forget")} />
          {connected && <p className="ss-db__warning">다시 연결하면 기존 연결과 미실행 SQL 초안이 사라집니다.</p>}
        </>}
      </form>}
      {error !== null && <InlineError error={error} onRetry={profiles ? undefined : refresh} />}
    </Dialog>
  );
}

function DbCredentials({ status, disabled, onForget }: {
  status: DbProfile["credential_status"];
  disabled: boolean;
  onForget: () => void;
}) {
  const [useSaved, setUseSaved] = useState(status === "saved");
  return <>
    {status === "saved" && <div className="ss-db__toolbar-actions">
      <label><input type="checkbox" checked={useSaved} disabled={disabled}
        onChange={(event) => setUseSaved(event.target.checked)} /> 저장된 비밀번호 사용</label>
      <Button size="sm" disabled={disabled} onClick={onForget}>저장된 비밀번호 삭제</Button>
    </div>}
    {!useSaved && <>
      <label className="ss-db__field">비밀번호
        <input className="ss-input" name="password" type="password" autoComplete="new-password"
          maxLength={4096} disabled={disabled} />
      </label>
      {status === "unavailable" ? <span className="ss-db__hint">이 환경에서는 비밀번호를 저장할 수 없습니다.</span>
        : <label><input type="checkbox" name="save" disabled={disabled} />
          {status === "saved" ? " 새 비밀번호로 교체" : " 비밀번호 저장"}</label>}
    </>}
  </>;
}
