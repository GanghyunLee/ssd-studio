import { useId, useState, type FormEvent } from "react";
import { ApiError, type VmMachine, type VmPhysicalDisk, type VmTarget } from "../../api";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { LoadingBlock } from "../ui/Spinner";
import { describeDisk, formatSize } from "./disks";

interface VmPhysicalDiskDialogProps {
  nvme?: boolean;
  target: VmTarget;
  machine: VmMachine;
  available: boolean;
  onTargetChanged: () => void;
  onClose: () => void;
  onStart: (diskIds: string[]) => Promise<void>;
}

function diskChoices(disks: VmPhysicalDisk[]) {
  const choices = new Map<string, { id: string; path: string; members: VmPhysicalDisk[] }>();
  for (const disk of disks) {
    for (const { id, path } of disk.controllers?.length ? disk.controllers : [disk]) {
      if (!choices.has(id)) choices.set(id, { id, path, members: [] });
      choices.get(id)!.members.push(disk);
    }
  }
  return [...choices.values()];
}

export function VmPhysicalDiskDialog({ nvme, target, machine, available, onTargetChanged, onClose, onStart }: VmPhysicalDiskDialogProps) {
  const api = useApi();
  const formId = useId();
  const [attempt, setAttempt] = useState(0);
  const inventory = useResource(String(attempt), async (signal) => {
    try {
      if (nvme) return { ...await api.listVmNvmeControllers(target, signal), disks: [], unmapped_controllers: [] };
      return { multi: true, controllers: [], ...await api.listVmPhysicalDisks(target, signal) };
    } catch (caught) {
      if (!signal.aborted && caught instanceof ApiError && caught.code === "environment_changed") onTargetChanged();
      throw caught;
    }
  });
  const [ids, setIds] = useState<string[]>([]);
  const win11 = nvme && machine.guest === "windows-11";
  const [accepted, setAccepted] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const disks = inventory.data?.disks ?? [];
  const unmapped = inventory.data?.unmapped_controllers ?? [];
  const choices = diskChoices(disks);
  const controllers = inventory.data?.controllers ?? [];
  const limit = nvme ? (inventory.data?.multi ? 16 : 1) : 64;
  const selectedDisks = new Set(choices.filter((c) => ids.includes(c.id)).flatMap((c) => c.members));
  const selectedControllers = controllers.filter((c) => ids.includes(c.id));
  const missing = controllers.filter((c) => c.subsysnqn && !ids.includes(c.id)
    && selectedControllers.some((selected) => selected.subsysnqn === c.subsysnqn));
  const valid = !missing.length && ids.length > 0 && ids.length <= limit && selectedDisks.size <= 128 && ids.every((id) => nvme
    ? controllers.some((c) => c.id === id && !c.blocked_reason)
    : choices.some((c) => c.id === id && c.members.every((d) => !d.blocked_reason)));
  const canSubmit = available && (!win11 || accepted) && valid && confirmed;
  const device = nvme ? "NVMe 컨트롤러" : "실제 디스크";

  function toggle(id: string) {
    setIds((prev) => prev.includes(id) ? prev.filter((i) => i !== id) : [...prev, id]);
    setAccepted(false);
    setConfirmed(false);
    setError(null);
  }

  function refresh() {
    setIds([]);
    setAccepted(false);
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
      await onStart(ids);
      onClose();
    } catch (caught) {
      setError(caught);
      setAccepted(false);
      setConfirmed(false);
      setStarting(false);
    }
  }

  return (
    <Dialog
      title={nvme ? "NVMe PCIe 직접 연결 후 시작" : "실제 디스크 연결 후 시작"}
      description={`${machine.name} · ${target.label} (${target.id}) · VM ${machine.machine_id}`}
      onClose={onClose}
      closeDisabled={starting}
      footer={(
        <>
          <Button variant="ghost" onClick={onClose} disabled={starting}>취소</Button>
          <Button type="submit" form={formId} variant="danger" busy={starting} disabled={!canSubmit}>연결하고 시작</Button>
        </>
      )}
    >
      <form id={formId} className="ss-vm-form" onSubmit={(event) => void submit(event)}>
        {nvme ? <p>선택한 PCIe 컨트롤러 전체와 하위 네임스페이스를 이번 실행에 할당합니다. 같은 NVMe 서브시스템의 컨트롤러는 모두 선택하세요. VM 종료와 복구 확인 전까지 호스트에서 사용하거나 분리하지 마세요.</p> : <>
        <p>이번 실행에만 블록 디스크로 연결합니다. 실제 NVMe 관리 명령은 전달되지 않습니다.</p>
        {machine.guest === "windows-10" && target.platform === "linux" && (
          <p><strong>실제 NVMe 구성을 시험하려면</strong> 이 창을 닫고 VM에서 ‘NVMe PCIe 직접 연결 후 시작’을 선택하세요. 직접 연결에도 컨트롤러마다 활성 네임스페이스가 하나 이상 필요합니다.</p>
        )}
        <p>{target.platform === "windows"
          ? "실행 호스트에서 미리 오프라인으로 둔 디스크와 관리자 권한이 필요합니다."
          : "실행 호스트에서 디스크를 사용하는 프로그램을 모두 종료하세요. 다른 사용자의 작업은 감지되지 않을 수 있습니다."}</p>
        </>}
        {inventory.status === "loading" ? (
          <LoadingBlock>{device}를 조회하는 중…</LoadingBlock>
        ) : inventory.error != null ? (
          <InlineError title={`${device}를 조회하지 못했습니다`} error={inventory.error} onRetry={refresh} />
        ) : (
          <>
            {!nvme && unmapped.map((item) => (
              <label key={item.path} className="ss-vm-disk-summary">
                <input type="checkbox" disabled />
                {" "}<strong>{item.path}</strong> · {describeDisk(item) || "모델·일련번호 미확인"}
                <br /><strong>선택 불가 · {item.blocked_reason}</strong>
              </label>
            ))}
            {nvme ? <>
              {!controllers.length && <p>NVMe 컨트롤러가 없습니다.</p>}
              {limit === 1 && controllers.length > 1 && <p>여러 컨트롤러를 연결하려면 호스트 VFIO 서비스를 업데이트하세요.</p>}
              {controllers.map((item) => (
                <label key={item.id} className="ss-vm-disk-summary">
                  <input type="checkbox" value={item.id} disabled={!!item.blocked_reason || starting || (!ids.includes(item.id) && ids.length >= limit)}
                    checked={ids.includes(item.id)} onChange={() => toggle(item.id)} />
                  {" "}<strong>{item.controller} {item.bdf}</strong> · PCI {item.vendor}:{item.device}
                  <br />{item.model || "모델 미확인"} · S/N {item.serial || "미확인"}
                  {item.subsysnqn && <><br />{item.subsysnqn} · CNTLID {item.cntlid}</>}
                  <br />드라이버 {item.driver || "없음"} · IOMMU 그룹 {item.group || "미확인"}
                  <br />네임스페이스 {item.namespaces.length}개
                  <span className="ss-vm-namespaces">{item.namespaces.map((ns) =>
                    <span key={ns.name}>{ns.name} · {ns.nsid ? "NSID " + ns.nsid + " · " : ""}{formatSize(ns.size)}</span>)}</span>
                  {item.blocked_reason && <><br /><strong>선택 불가 · {item.blocked_reason}</strong></>}
                </label>
              ))}
              {missing.length > 0 && <p role="status">같은 서브시스템에서 추가로 필요한 컨트롤러 · {missing.map((c) => c.controller || c.bdf).join(", ")}</p>}
              <p>컨트롤러 {ids.length}개 선택 · Windows 기본 StorNVMe의 Namespace Management와 Attachment는 WinPE 전용입니다. 네임스페이스 구성이 바뀌면 호스트 복구 시 관리자 확인이 필요합니다.</p>
              <p id={`${formId}-risk`}><strong>모든 네임스페이스의 원본 데이터와 펌웨어가 변경될 수 있습니다.</strong> 부팅 중에도 쓰기가 발생할 수 있습니다.</p>
              {win11 && <>
                <p>장치 변경으로 BitLocker 복구 키가 필요할 수 있습니다. 호스트는 Windows 설치나 로그인 성공을 판정하지 않습니다.</p>
                <label className="ss-vm-disk-confirm">
                  <input type="checkbox" checked={accepted} onChange={(event) => setAccepted(event.target.checked)} disabled={!valid || starting} />
                  Windows 11 설치, ISO 없는 가상 디스크 부팅·정상 종료, UEFI·Secure Boot·TPM 2.0, VM 전체 백업과 복구 키 별도 보관을 확인했습니다
                </label>
              </>}
              <label className="ss-vm-disk-confirm">
                <input type="checkbox" aria-describedby={`${formId}-risk`} checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} disabled={!valid || starting} />
                이번 실행에 선택한 컨트롤러 전체의 직접 연결과 쓰기를 허용합니다
              </label>
            </> : disks.length === 0 ? (!unmapped.length && <p>연결할 수 있는 실제 디스크가 없습니다.</p>) : (
              <>
                {choices.map(({ id, path, members }) => {
                  const blocked = members.find((d) => d.blocked_reason);
                  const grouped = !!members[0]?.controllers?.length;
                  return (
                    <label key={id} className="ss-vm-disk-summary">
                      <input type="checkbox" checked={ids.includes(id)} onChange={() => toggle(id)}
                        disabled={!!blocked || starting || (!ids.includes(id) && ids.length >= limit)} />
                      {" "}<strong>{path}</strong> · {describeDisk(members[0]!)} · {formatSize(members.reduce((total, d) => total + d.size, 0))}
                      {grouped && <>
                        <br />네임스페이스 {members.length}개
                        <span className="ss-vm-namespaces">{members.map((d) =>
                          <span key={d.id}>{d.path} · {formatSize(d.size)}{d.controllers!.length > 1 && " · 공유"}
                            {!!d.alternate_paths?.length && <> · 함께 잠글 경로 {d.alternate_paths.map((p) => p.path).join(", ")}</>}
                          </span>)}</span>
                      </>}
                      {blocked && <><br /><strong>선택 불가 · {blocked.path} · {blocked.blocked_reason}</strong></>}
                    </label>
                  );
                })}
                <p>{ids.length}개 선택 · 연결할 블록 디스크 {selectedDisks.size}개
                  {selectedDisks.size > 128 && <strong> · 최대 128개까지 연결할 수 있습니다.</strong>}</p>
                <p id={`${formId}-risk`}>
                  <strong>게스트가 부팅 중에도 디스크에 쓸 수 있습니다.</strong>{" "}
                  게스트의 쓰기가 호스트의 원본 디스크에 즉시 반영됩니다. VM이 종료될 때까지 호스트에서 이 디스크를 사용하지 마세요.
                </p>
                <label className="ss-vm-disk-confirm">
                  <input type="checkbox" aria-describedby={`${formId}-risk`} checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} disabled={!valid || starting} />
                  선택한 실제 디스크에 쓰기를 허용합니다
                </label>
              </>
            )}
            <div><Button size="sm" variant="ghost" onClick={refresh} disabled={starting}>{nvme ? "컨트롤러" : "디스크"} 목록 새로고침</Button></div>
          </>
        )}
        {!available && !starting && <p role="status">가상 머신을 시작할 수 있는 상태인지 다시 확인하세요.</p>}
        {error != null && <InlineError title={`${device}를 연결해 시작하지 못했습니다`} error={error} />}
      </form>
    </Dialog>
  );
}
