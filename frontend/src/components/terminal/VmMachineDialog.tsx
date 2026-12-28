import { useId, useState, type FormEvent } from "react";
import type { VmGuest, VmMachine, VmMachineInput } from "../../api";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";

export const VM_GUEST_LABELS: Record<VmGuest, string> = {
  linux: "Linux",
  "windows-11": "Windows 11 x64",
  "windows-10": "Windows 10 x64",
  "windows-server-2025": "Windows Server 2025",
};

interface VmMachineDialogProps {
  machine?: VmMachine;
  isos: string[];
  diskLimit: number;
  graphics: boolean;
  windowsHost: boolean;
  win11Block: string | null;
  approved?: string;
  available: boolean;
  onClose: () => void;
  onSave: (input: VmMachineInput) => Promise<void>;
}

export function VmMachineDialog({ machine, isos, diskLimit, graphics, windowsHost, win11Block, approved, available, onClose, onSave }: VmMachineDialogProps) {
  const formId = useId();
  const [iso, setIso] = useState(machine?.iso ?? "");
  const [boot, setBoot] = useState(machine?.boot ?? "iso");
  const [guest, setGuest] = useState<VmGuest>(machine?.guest ?? "linux");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const win11 = guest === "windows-11";
  const windowsGuest = guest !== "linux";
  const windowsOnWindows = windowsGuest && windowsHost;
  const minMemory = windowsGuest ? 4096 : 256;
  const minDisk = win11 ? 64 : windowsGuest ? 32 : 1;
  const canSave = available && (!win11 || (!win11Block && graphics)) && (!!machine || (diskLimit >= minDisk && (!windowsGuest || graphics)));

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || !canSave) return;
    const fields = new FormData(event.currentTarget);
    const name = String(fields.get("name") ?? "").trim();
    if (!name) {
      setError(new Error("VM 이름을 입력하세요."));
      return;
    }
    setError(null);
    setSaving(true);
    try {
      await onSave({
        name,
        iso: iso || null,
        boot: iso ? boot : "disk",
        memory_mb: Number(fields.get("memory_mb")),
        cpus: Number(fields.get("cpus")),
        force_tcg: fields.has("force_tcg"),
        disk_gb: machine?.disk_gb ?? Number(fields.get("disk_gb")),
        guest,
      });
      onClose();
    } catch (caught) {
      setError(caught);
      setSaving(false);
    }
  }

  return (
    <Dialog
      title={machine ? "VM 설정" : "VM 만들기"}
      onClose={onClose}
      closeDisabled={saving}
      footer={(
        <>
          <Button variant="ghost" onClick={onClose} disabled={saving}>취소</Button>
          <Button type="submit" form={formId} variant="primary" busy={saving} disabled={!canSave}>
            {machine ? "저장" : "만들기"}
          </Button>
        </>
      )}
    >
      <form id={formId} className="ss-vm-form" onSubmit={(event) => void submit(event)}>
        <Field label="VM 이름">
          <input className="ss-input" name="name" required maxLength={64} defaultValue={machine?.name} />
        </Field>
        <Field label="게스트 프로필" hint={win11 ? "Linux KVM · UEFI Secure Boot · TPM 2.0 · 그래픽 필수 · 2 vCPU, 4096 MiB, 64 GiB 이상" : windowsGuest ? "x86-64 BIOS 설치 ISO, 그래픽 콘솔, 메모리 4096 MiB 및 디스크 32 GiB 이상이 필요합니다." : undefined}>
          {machine ? (
            <input className="ss-input" value={VM_GUEST_LABELS[guest]} readOnly />
          ) : (
            <select className="ss-select" value={guest} onChange={(event) => setGuest(event.target.value as VmGuest)}>
              <option value="linux">{VM_GUEST_LABELS.linux}</option>
              <option value="windows-10">{VM_GUEST_LABELS["windows-10"]}</option>
              <option value="windows-11">{VM_GUEST_LABELS["windows-11"]}</option>
              <option value="windows-server-2025">{VM_GUEST_LABELS["windows-server-2025"]}</option>
            </select>
          )}
        </Field>
        {win11 && (
          <div className="ss-muted">
            {win11Block ? <strong role="alert">{win11Block}</strong> : <span>관리자 검토 구성 · {approved}. 게스트 인식은 설치 후 확인하세요.</span>}
            <div>네트워크가 없습니다. Home·개인용 Pro 초기 설정에는 인터넷과 Microsoft 계정이 필요합니다. 승인된 오프라인 설치 ISO를 사용하세요.</div>
            <div>BitLocker 복구 키를 별도 보관하고 종료 후 디스크·설정·UEFI 변수·TPM 상태를 함께 백업하세요.</div>
          </div>
        )}
        {!machine && windowsGuest && !graphics && <p>이 실행 대상에서 그래픽 콘솔을 사용할 수 없습니다.</p>}
        {!machine && windowsGuest && diskLimit < minDisk && <p>{VM_GUEST_LABELS[guest]} VM을 만들려면 실행 대상에 {minDisk} GiB 이상의 여유 공간이 필요합니다.</p>}
        <Field label="설치 ISO">
          <select
            className="ss-select"
            required={!machine}
            value={iso}
            onChange={(event) => setIso(event.target.value)}
          >
            <option value="">{machine ? "연결 안 함" : "ISO 선택"}</option>
            {iso && !isos.includes(iso) && <option value={iso}>{iso} (파일 없음)</option>}
            {isos.map((name) => <option key={name}>{name}</option>)}
          </select>
        </Field>
        <Field label="부팅 순서" hint={iso && boot === "iso" ? win11 ? "처음에만 DVD 부팅 키를 누르세요. 재부팅 때는 기다리고 설치 후 ISO를 분리하세요." : "전원을 켤 때는 ISO에서, 재부팅할 때는 디스크에서 시작합니다. 설치 후 ISO를 분리하세요." : undefined}>
          <select className="ss-select" value={iso ? boot : "disk"} onChange={(event) => setBoot(event.target.value as VmMachine["boot"])}>
            <option value="iso" disabled={!iso}>ISO 우선</option>
            <option value="disk">디스크 우선</option>
          </select>
        </Field>
        <div className="ss-vm-dock__fields">
          <Field label="메모리 (MiB)">
            <input key={guest} className="ss-input" name="memory_mb" type="number" required min={minMemory} max={65_536} defaultValue={machine?.memory_mb ?? (windowsGuest ? 4096 : 2048)} />
          </Field>
          <Field label="CPU 수">
            <input key={guest} className="ss-input" name="cpus" type="number" required min={win11 ? 2 : 1} max={32} defaultValue={machine?.cpus ?? (!win11 && windowsOnWindows ? 1 : 2)} />
          </Field>
          <Field label="디스크 용량 (GiB)">
            <input key={guest} className="ss-input" name="disk_gb" type="number" required min={minDisk} max={machine ? 2048 : diskLimit} readOnly={!!machine} defaultValue={machine?.disk_gb ?? Math.min(windowsGuest ? 64 : 24, diskLimit)} />
          </Field>
        </div>
        {!win11 && <Field
          label="TCG 강제 사용"
          hint={windowsOnWindows
            ? `WHPX에서 ${VM_GUEST_LABELS[guest]} 부팅이 멈추거나 불안정하면 이 옵션을 선택하세요. TCG는 소프트웨어 가속으로 실행 속도가 느려질 수 있습니다.`
            : "하드웨어 가속에서 부팅이나 설치가 불안정할 때 선택하세요. TCG는 소프트웨어 가속으로 실행 속도가 느려질 수 있습니다."}
        >
          <input name="force_tcg" type="checkbox" defaultChecked={machine?.force_tcg ?? false} />
        </Field>}
        {error != null && <InlineError title={machine ? "VM 설정을 저장하지 못했습니다" : "VM을 만들지 못했습니다"} error={error} />}
      </form>
    </Dialog>
  );
}
