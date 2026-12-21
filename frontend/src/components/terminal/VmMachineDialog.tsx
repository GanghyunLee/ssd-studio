import { useId, useState, type FormEvent } from "react";
import type { VmMachine, VmMachineInput } from "../../api";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";

interface VmMachineDialogProps {
  machine?: VmMachine;
  isos: string[];
  diskLimit: number;
  available: boolean;
  onClose: () => void;
  onSave: (input: VmMachineInput) => Promise<void>;
}

export function VmMachineDialog({ machine, isos, diskLimit, available, onClose, onSave }: VmMachineDialogProps) {
  const formId = useId();
  const [iso, setIso] = useState(machine?.iso ?? "");
  const [boot, setBoot] = useState(machine?.boot ?? "iso");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || !available) return;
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
        disk_gb: machine?.disk_gb ?? Number(fields.get("disk_gb")),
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
      onClose={saving ? () => {} : onClose}
      footer={(
        <>
          <Button variant="ghost" onClick={onClose} disabled={saving}>취소</Button>
          <Button type="submit" form={formId} variant="primary" busy={saving} disabled={!available}>
            {machine ? "저장" : "만들기"}
          </Button>
        </>
      )}
    >
      <form id={formId} className="ss-vm-form" onSubmit={(event) => void submit(event)}>
        <Field label="VM 이름">
          <input className="ss-input" name="name" required maxLength={64} defaultValue={machine?.name} />
        </Field>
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
        <Field label="부팅 순서" hint={iso && boot === "iso" ? "전원을 켤 때는 ISO에서, 재부팅할 때는 디스크에서 시작합니다. 설치 후 ISO를 분리하세요." : undefined}>
          <select className="ss-select" value={iso ? boot : "disk"} onChange={(event) => setBoot(event.target.value as VmMachine["boot"])}>
            <option value="iso" disabled={!iso}>ISO 우선</option>
            <option value="disk">디스크 우선</option>
          </select>
        </Field>
        <div className="ss-vm-dock__fields">
          <Field label="메모리 (MiB)">
            <input className="ss-input" name="memory_mb" type="number" required min={256} max={65_536} defaultValue={machine?.memory_mb ?? 2048} />
          </Field>
          <Field label="CPU 수">
            <input className="ss-input" name="cpus" type="number" required min={1} max={32} defaultValue={machine?.cpus ?? 2} />
          </Field>
          <Field label="디스크 용량 (GiB)">
            <input className="ss-input" name="disk_gb" type="number" required min={1} max={machine ? 2048 : diskLimit} readOnly={!!machine} defaultValue={machine?.disk_gb ?? Math.min(24, diskLimit)} />
          </Field>
        </div>
        {error != null && <InlineError title={machine ? "VM 설정을 저장하지 못했습니다" : "VM을 만들지 못했습니다"} error={error} />}
      </form>
    </Dialog>
  );
}
