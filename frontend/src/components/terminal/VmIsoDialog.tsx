import { memo, useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { ApiError, type VmStatus, type VmTarget } from "../../api";
import { useApi } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { ConfirmDialog, Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { vmRuns } from "./vmInventory";
import { Field } from "../ui/Field";

const MAX_ISO_BYTES = 64 * 2 ** 30;

interface VmIsoDialogProps {
  target: VmTarget;
  status: VmStatus | null | undefined;
  available: boolean;
  onRefresh: () => void;
  onTargetChanged: () => void;
  onRemove: (name: string) => Promise<void>;
  onClose: () => void;
}

export function VmIsoDialog({ target, status, available, onRefresh, onTargetChanged, onRemove, onClose }: VmIsoDialogProps) {
  const api = useApi();
  const progressId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const uploadRef = useRef<AbortController | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [loaded, setLoaded] = useState(0);
  const [uploading, setUploading] = useState(false);
  const [notice, setNotice] = useState("");
  const [checksum, setChecksum] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [remove, setRemove] = useState<string | null>(null);

  const requestRemoval = useCallback((name: string) => {
    setFile(null);
    setRemove(name);
  }, []);

  useEffect(() => () => {
    uploadRef.current?.abort();
    uploadRef.current = null;
  }, []);

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || !status || !available || uploadRef.current) return;
    setNotice("");
    setChecksum("");
    setError(null);
    if (!/\.iso$/i.test(file.name) || file.size < 512 || file.size > MAX_ISO_BYTES) {
      setError(new Error("512 B 이상, 64 GiB 이하의 .iso 파일을 선택하세요."));
      return;
    }
    if (status.isos.includes(file.name) || file.size > status.free_bytes) {
      setError(new Error(status.isos.includes(file.name) ? "이미 같은 이름의 ISO가 있습니다." : "실행 대상의 여유 공간이 부족합니다."));
      return;
    }
    const controller = new AbortController();
    uploadRef.current = controller;
    setLoaded(0);
    setUploading(true);
    try {
      const result = await api.uploadVmIso(target, file, {
        signal: controller.signal,
        onProgress: (bytes) => setLoaded(Math.min(bytes, file.size)),
      });
      if (uploadRef.current !== controller) return;
      setNotice(`${result.name} 업로드 완료`);
      setChecksum(result.sha256);
      setFile(null);
      if (inputRef.current) inputRef.current.value = "";
    } catch (caught) {
      if (uploadRef.current !== controller) return;
      if (controller.signal.aborted) setNotice("ISO 업로드를 취소했습니다.");
      else {
        setError(caught);
        if (caught instanceof ApiError && caught.code === "environment_changed") onTargetChanged();
      }
    } finally {
      if (uploadRef.current === controller) {
        uploadRef.current = null;
        setUploading(false);
        onRefresh();
      }
    }
  }

  if (remove) {
    return (
      <ConfirmDialog
        title="ISO 삭제"
        tone="danger"
        confirmLabel="ISO 삭제"
        message={<p><strong>{remove}</strong> 파일을 <strong>{target.label}</strong>에서 삭제합니다.</p>}
        onClose={() => setRemove(null)}
        onConfirm={() => {
          if (!available || !status || vmRuns(status).some(run => run.iso === remove)
            || status.machines.some(machine => machine.iso === remove)) {
            throw new Error("ISO를 삭제하기 전에 모든 VM에서 분리하세요.");
          }
          return onRemove(remove);
        }}
      />
    );
  }

  return (
    <Dialog
      title="ISO 관리"
      description={target.label}
      onClose={onClose}
      closeDisabled={uploading}
      footer={<Button variant="ghost" onClick={onClose} disabled={uploading}>닫기</Button>}
    >
      <form className="ss-vm-form" onSubmit={(event) => void upload(event)}>
        <Field label="설치 ISO 파일">
          <input
            ref={inputRef}
            className="ss-input"
            type="file"
            accept=".iso"
            disabled={uploading || !available}
            onChange={(event) => {
              setFile(event.target.files?.[0] ?? null);
              setNotice("");
              setChecksum("");
              setError(null);
            }}
          />
        </Field>
        {target.platform === "windows" && file && /[^\x20-\x7e]/.test(file.name) && (
          <p className="ss-muted">Windows QEMU 호환성을 위해 대상에 저장할 사본에는 영문·숫자와 파일명 해시를 사용합니다. 원본 이름은 유지됩니다.</p>
        )}
        <div className="ss-vm-dock__row">
          <Button type="submit" variant="primary" size="sm" disabled={!file || uploading || !available}>ISO 업로드</Button>
          {uploading && <Button size="sm" onClick={() => uploadRef.current?.abort()}>업로드 취소</Button>}
        </div>
        {uploading && file && (
          <div className="ss-vm-upload">
            <label htmlFor={progressId}>
              {loaded >= file.size ? "전송 완료 · 대상에서 검증 중…" : `전송 중 ${Math.floor(loaded * 100 / file.size)}%`}
            </label>
            <progress id={progressId} max={file.size} value={loaded} />
          </div>
        )}
        {notice && <p className="ss-muted" role="status">{notice}</p>}
        {checksum && <p className="ss-muted">SHA-256 <code style={{ overflowWrap: "anywhere" }}>{checksum}</code></p>}
        {error != null && <InlineError title="ISO를 업로드하지 못했습니다" error={error} />}
      </form>
      {status && <IsoList status={status} disabled={!available || uploading} onRemove={requestRemoval} />}
    </Dialog>
  );
}

// Upload progress changes much more often than the host inventory.
const IsoList = memo(function IsoList({ status, disabled, onRemove }: {
  status: VmStatus;
  disabled: boolean;
  onRemove: (name: string) => void;
}) {
  const names = new Map<string, string[]>();
  for (const machine of status.machines) {
    if (!machine.iso) continue;
    const group = names.get(machine.iso);
    if (group) group.push(machine.name);
    else names.set(machine.iso, [machine.name]);
  }
  const running = new Set(status.instances?.map(run => run.iso));
  return (
    <>
      {status.isos.length === 0 && <p className="ss-muted">저장된 설치 ISO가 없습니다.</p>}
      {status.isos.length > 0 && (
        <ul className="ss-vm-list" aria-label="저장된 설치 ISO">
          {status.isos.map((name) => {
            const machines = names.get(name);
            const inUse = status.iso === name || running.has(name) || !!machines;
            return (
              <li key={name} className="ss-vm-list__item">
                <div className="ss-vm-list__main">
                  <strong>{name}</strong>
                  {inUse && <span className="ss-muted">{machines ? `연결된 VM · ${machines.join(", ")}` : "실행 중인 VM에 연결됨"}</span>}
                </div>
                <Button size="sm" variant="ghost" aria-label={`${name} 삭제`} disabled={disabled || inUse} onClick={() => onRemove(name)}>삭제</Button>
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
});
