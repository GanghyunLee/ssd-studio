import { FolderOpen, Save } from "lucide-react";
import { useState } from "react";
import { isAbortError, type SsdProfile } from "../../api";
import { useApi } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { useNotify } from "../ui/Toasts";
import { canPickProfilePath, readProfileFile, saveProfileFile } from "./ssdProfileFile";

type Props = { onClose: () => void } & (
  | { profile: SsdProfile; onImported?: never }
  | { profile?: never; onImported: (profile: SsdProfile) => void }
);

export function SsdProfileFileDialog({ profile, onClose, onImported }: Props) {
  const api = useApi();
  const notify = useNotify();
  const [file, setFile] = useState<File>();
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const picker = canPickProfilePath();

  async function submit() {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      if (profile) {
        await saveProfileFile(profile);
        notify.info(picker ? "프로파일 파일을 저장했습니다." : "프로파일 다운로드를 요청했습니다.");
        onClose();
      } else if (file) {
        onImported(await api.createSsdProfile(await readProfileFile(file)));
      }
    } catch (caught) {
      if (!isAbortError(caught)) setError(caught);
    } finally {
      setBusy(false);
    }
  }

  return <Dialog title={profile ? "프로파일을 파일로 저장" : "프로파일 파일 열기"}
    onClose={onClose} closeDisabled={busy}
    footer={<>
      <Button variant="ghost" disabled={busy} onClick={onClose}>취소</Button>
      <Button variant="primary" icon={profile ? <Save size={15} /> : <FolderOpen size={15} />}
        disabled={!profile && !file} busy={busy} onClick={() => void submit()}>
        {profile ? picker ? "저장 위치 선택" : "다운로드" : "새 프로파일로 가져오기"}
      </Button>
    </>}>
    {profile ? <>
      <p><strong>{profile.name}</strong> · 응답 규칙 {profile.rules.length}개</p>
      <p>동료와 공유하거나 백업할 수 있는 .ssd.json 파일로 저장합니다.
        {picker ? " 저장할 폴더와 파일 이름을 선택하세요." : " 저장 위치는 브라우저의 다운로드 설정을 따릅니다."}</p>
      <p>원본 일련번호와 보안 데이터가 포함될 수 있습니다. 신뢰하는 사람과만 공유하세요.</p>
    </> : <>
      <Field label="SSD 프로파일 파일 (.ssd.json)">
        <input type="file" accept=".json" disabled={busy}
          onChange={event => { setFile(event.target.files?.[0]); setError(null); }} />
      </Field>
      <p>기존 프로파일은 그대로 유지합니다. 가져온 규칙은 직접 정의로 표시됩니다.</p>
    </>}
    {error != null && <InlineError error={error} />}
  </Dialog>;
}
