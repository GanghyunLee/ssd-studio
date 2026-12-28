import { useState } from "react";
import type { SsdProfileRef, VmMachine, VmTarget } from "../../api";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";

interface VmSsdProfileDialogProps {
  machine: VmMachine;
  target: VmTarget;
  available: boolean;
  onClose: () => void;
  onStart: (profile: SsdProfileRef) => Promise<void>;
}

export function VmSsdProfileDialog({ machine, target, available, onClose, onStart }: VmSsdProfileDialogProps) {
  const api = useApi();
  const [attempt, setAttempt] = useState(0);
  const list = useResource(String(attempt), (signal) => api.listSsdProfiles(signal));
  const [profileId, setProfileId] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const selected = list.data?.profiles.find((item) => item.id === profileId);

  function refresh() {
    setAttempt((n) => n + 1);
    setProfileId("");
    setConfirmed(false);
    setError(null);
  }

  async function start() {
    if (!available || !selected || !confirmed || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onStart(selected);
      onClose();
    } catch (caught) {
      setError(caught);
      setConfirmed(false);
      setBusy(false);
    }
  }

  return (
    <Dialog title="SSD 프로파일 연결 후 시작" description={`${machine.name} · ${target.label} · VM ${machine.machine_id}`}
      onClose={onClose}
      closeDisabled={busy}
      footer={<>
        <Button variant="ghost" disabled={busy} onClick={onClose}>취소</Button>
        <Button variant="primary" disabled={!available || !selected || !confirmed} busy={busy}
          onClick={() => void start()}>연결하고 시작</Button>
      </>}>
      <p>이번 실행에만 1 GiB 가상 NVMe를 추가합니다. 이 장치에 쓴 데이터는 저장되지 않습니다. 실제 디스크 및 PCIe 직접 연결과 함께 사용할 수 없습니다.</p>
      {list.status === "loading" && <LoadingBlock>프로파일 목록을 읽는 중…</LoadingBlock>}
      {list.error != null && <InlineError error={list.error} onRetry={refresh} />}
      {list.data && <>
        <Field label="SSD 프로파일" action={<Button onClick={refresh} disabled={busy}>목록 새로고침</Button>}>
          <select className="ss-select" disabled={busy || !list.data.profiles.length} value={profileId}
            onChange={(e) => { setProfileId(e.target.value); setConfirmed(false); setError(null); }}>
            <option value="">프로파일 선택</option>
            {list.data.profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.id.slice(0, 8)}</option>)}
          </select>
        </Field>
        {!list.data.profiles.length && <p>가상 머신 관리에서 SSD 프로파일을 먼저 만드세요.</p>}
        {selected && <p className="ss-vm-disk-summary">{selected.name} · 버전 <code title={selected.revision}>{selected.revision.slice(0, 12)}</code>
          {" · "}장치 수집 {selected.captured_count}개 · 직접 정의 {selected.rule_count - selected.captured_count}개</p>}
        <label className="ss-vm-disk-confirm">
          <input type="checkbox" disabled={busy || !selected} checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
          일련번호와 보안 데이터를 포함할 수 있는 규칙을 실행 호스트와 게스트에 전달합니다
        </label>
      </>}
      {error != null && <InlineError title="프로파일을 연결하지 못했습니다" error={error} />}
    </Dialog>
  );
}
