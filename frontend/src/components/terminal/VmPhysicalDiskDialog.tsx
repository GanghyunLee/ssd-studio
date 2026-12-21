import { useId, useState, type FormEvent } from "react";
import { ApiError, type VmMachine, type VmTarget } from "../../api";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";
import { describeDisk, formatSize } from "./disks";

interface VmPhysicalDiskDialogProps {
  target: VmTarget;
  machine: VmMachine;
  available: boolean;
  onTargetChanged: () => void;
  onClose: () => void;
  onStart: (diskId: string) => Promise<void>;
}

export function VmPhysicalDiskDialog({ target, machine, available, onTargetChanged, onClose, onStart }: VmPhysicalDiskDialogProps) {
  const api = useApi();
  const formId = useId();
  const [attempt, setAttempt] = useState(0);
  const inventory = useResource(String(attempt), async (signal) => {
    try {
      return await api.listVmPhysicalDisks(target, signal);
    } catch (caught) {
      if (!signal.aborted && caught instanceof ApiError && caught.code === "environment_changed") onTargetChanged();
      throw caught;
    }
  });
  const [diskId, setDiskId] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const disks = inventory.data?.disks ?? [];
  const selectedDisk = disks.find(({ id, blocked_reason }) => id === diskId && !blocked_reason);
  const canSubmit = available && !!selectedDisk && confirmed;

  function refresh() {
    setDiskId("");
    setConfirmed(false);
    setError(null);
    setAttempt((current) => current + 1);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (starting || !canSubmit) return;
    setError(null);
    setStarting(true);
    try {
      await onStart(diskId);
      onClose();
    } catch (caught) {
      setError(caught);
      setConfirmed(false);
      setStarting(false);
    }
  }

  return (
    <Dialog
      title="실제 디스크 연결 후 시작"
      description={`${machine.name} · ${target.label} · VM ${machine.machine_id.slice(0, 8)}`}
      onClose={starting ? () => {} : onClose}
      footer={(
        <>
          <Button variant="ghost" onClick={onClose} disabled={starting}>취소</Button>
          <Button type="submit" form={formId} variant="danger" busy={starting} disabled={!canSubmit}>연결하고 시작</Button>
        </>
      )}
    >
      <form id={formId} className="ss-vm-form" onSubmit={(event) => void submit(event)}>
        <p>이번 실행에만 가상 디스크와 함께 연결합니다. 게스트에서는 일련번호 <code>SSD-STUDIO-DATA</code>로 표시됩니다.</p>
        <p>{target.platform === "windows"
          ? "실행 호스트에서 미리 오프라인으로 둔 디스크와 관리자 권한이 필요합니다."
          : "실행 호스트에서 디스크를 사용하는 프로그램을 모두 종료하세요. 다른 사용자의 작업은 감지되지 않을 수 있습니다."}</p>
        {inventory.status === "loading" ? (
          <LoadingBlock>실제 디스크를 조회하는 중…</LoadingBlock>
        ) : inventory.error != null ? (
          <InlineError title="실제 디스크를 조회하지 못했습니다" error={inventory.error} onRetry={refresh} />
        ) : (
          <>
            {disks.length === 0 ? <p>연결할 수 있는 실제 디스크가 없습니다.</p> : (
              <>
                <Field label="실제 디스크">
                  <select className="ss-select" value={diskId} disabled={starting} onChange={(event) => {
                    setDiskId(event.target.value);
                    setConfirmed(false);
                  }}>
                    <option value="">디스크 선택</option>
                    {disks.map((disk) => (
                      <option key={disk.id} value={disk.id} disabled={!!disk.blocked_reason}>
                        {[disk.path, describeDisk(disk), formatSize(disk.size), disk.blocked_reason].filter(Boolean).join(" · ")}
                      </option>
                    ))}
                  </select>
                </Field>
                {disks.every(({ blocked_reason }) => !!blocked_reason) && <p>연결할 수 있는 실제 디스크가 없습니다.</p>}
                {selectedDisk && (
                  <p className="ss-vm-disk-summary">
                    <strong>{selectedDisk.path}</strong> · {[describeDisk(selectedDisk), formatSize(selectedDisk.size)].filter(Boolean).join(" · ")}
                  </p>
                )}
                <p id={`${formId}-risk`}>
                  <strong>게스트가 부팅 중에도 디스크에 쓸 수 있습니다.</strong>{" "}
                  게스트의 쓰기가 호스트의 원본 디스크에 즉시 반영됩니다. VM이 종료될 때까지 호스트에서 이 디스크를 사용하지 마세요.
                </p>
                <label className="ss-vm-disk-confirm">
                  <input type="checkbox" aria-describedby={`${formId}-risk`} checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} disabled={!selectedDisk || starting} />
                  선택한 실제 디스크에 쓰기를 허용합니다
                </label>
              </>
            )}
            <div><Button size="sm" variant="ghost" onClick={refresh} disabled={starting}>디스크 목록 새로고침</Button></div>
          </>
        )}
        {!available && !starting && <p role="status">가상 머신을 시작할 수 있는 상태인지 다시 확인하세요.</p>}
        {error != null && <InlineError title="실제 디스크를 연결해 시작하지 못했습니다" error={error} />}
      </form>
    </Dialog>
  );
}
