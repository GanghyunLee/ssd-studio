import { Snowflake } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ApiError, type VmGuest, type VmMachine, type VmStatus, type VmTarget } from "../../api";
import { useStudioEvents } from "../../state/events";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { Badge, InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";
import { describeDisk, formatSize } from "./disks";
import { VmGraphicsDialog } from "./VmGraphicsDialog";
import { VmIsoDialog } from "./VmIsoDialog";
import { VM_GUEST_LABELS, VmMachineDialog } from "./VmMachineDialog";
import { VmPhysicalDiskDialog } from "./VmPhysicalDiskDialog";

const VM_POLL_INTERVAL_MS = 5_000;
const GIB = 2 ** 30;
const MIB = 2 ** 20;

const STATE_BADGES = {
  stopped: { label: "정지됨", tone: "subtle" },
  running: { label: "실행 중", tone: "success" },
  unknown: { label: "상태 확인 불가", tone: "warning" },
} as const;

const POWER_CONFIRMATIONS = {
  stop: {
    title: "가상 머신 전원 끄기", label: "전원 끄기",
    warning: "VM 전원이 즉시 꺼지고 게스트 디스크의 변경 사항이 사라집니다.",
  },
  force: {
    title: "가상 머신 강제 종료", label: "강제 종료",
    warning: "VM 전원이 즉시 꺼집니다. 저장하지 않은 데이터가 유실되거나 디스크가 손상될 수 있습니다.",
  },
  reset: {
    title: "가상 머신 리셋", label: "리셋",
    warning: "VM이 즉시 다시 시작됩니다. 저장하지 않은 데이터가 유실되거나 디스크가 손상될 수 있습니다.",
  },
} as const;

type PowerConfirmation = keyof typeof POWER_CONFIRMATIONS;
type VmDialog =
  | { type: "create" }
  | { type: "edit" | "delete" | "physical-disk"; machine: VmMachine }
  | { type: "isos" }
  | { type: "graphics"; vmId: string; name: string; guest: VmGuest }
  | { type: "power"; vmId: string; name: string; action: PowerConfirmation };

interface StatusResult {
  status: VmStatus | null;
  error: unknown;
}

type OpenConsole = (targetId: string, vmId: string) => Promise<void>;

function verifyTarget(status: VmStatus, targetId: string): VmStatus {
  if (status.environment_id !== targetId) throw new Error("선택한 실행 대상의 상태를 받지 못했습니다.");
  return status;
}

function freeSpace(bytes: number): string {
  const gib = bytes >= GIB;
  const size = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 1 }).format(bytes / (gib ? GIB : MIB));
  return `${size} ${gib ? "GiB" : "MiB"}`;
}

function machineTag(machine: VmMachine) {
  return <code className="ss-muted" title={machine.machine_id}>{machine.machine_id.slice(0, 8)}</code>;
}

export function VmDock({ active, onOpenConsole }: { active: boolean; onOpenConsole: OpenConsole }) {
  const api = useApi();
  const targets = useResource(active ? "vm-targets" : null, (signal) => api.listVmTargets(signal));
  useStudioEvents(["environments_changed"], targets.reload);
  const [selectedTarget, setSelectedTarget] = useState<VmTarget | null>(null);
  const [selectedImage, setSelectedImage] = useState("");
  const [mode, setMode] = useState<"machines" | "raw">("machines");
  const [busyTarget, setBusyTarget] = useState<string | null>(null);
  const target = targets.data?.find((item) =>
    item.id === selectedTarget?.id && item.target_version === selectedTarget.target_version
  );
  const targetKey = target ? JSON.stringify([target.id, target.target_version]) : null;

  useEffect(() => {
    if (selectedTarget && targets.data && !target) {
      setSelectedTarget(null);
      setSelectedImage("");
    }
  }, [selectedTarget, target, targets.data]);

  function setTargetBusy(busy: boolean) {
    if (busy) setBusyTarget(targetKey);
    else setBusyTarget((current) => current === targetKey ? null : current);
  }

  if (!active) return null;

  return (
    <section className="ss-vm-dock" aria-label="가상 머신 관리">
      <header className="ss-vm-dock__header">
        <h2>가상 머신 관리</h2>
        <p>VM은 호스트별로 관리합니다. 콘솔을 닫아도 VM은 계속 실행됩니다.</p>
      </header>
      {!targets.data && targets.status === "loading" && <LoadingBlock>실행 대상을 불러오는 중…</LoadingBlock>}
      {targets.error != null && (
        <InlineError title="실행 대상을 불러오지 못했습니다" error={targets.error} onRetry={targets.reload} />
      )}
      {targets.data?.length === 0 && (
        <p>사용할 수 있는 실행 대상이 없습니다. 로컬 Linux 또는 Windows, WSL2, SSH로 등록한 Linux 또는 Windows 호스트를 사용하세요.</p>
      )}
      {targets.data && targets.data.length > 0 && (
        <Field label="VM 실행 대상">
          <select
            className="ss-select"
            value={target?.id ?? ""}
            disabled={targetKey !== null && busyTarget === targetKey}
            onChange={(event) => {
              setSelectedTarget(targets.data?.find((item) => item.id === event.target.value) ?? null);
              setSelectedImage("");
            }}
          >
            <option value="">실행 대상 선택</option>
            {targets.data.map(({ id, label, platform }) => (
              <option key={id} value={id}>{label} · {platform === "windows" ? "Windows" : "Linux"}</option>
            ))}
          </select>
        </Field>
      )}
      {target && targetKey && (
        <VmTargetDock
          key={targetKey}
          target={target}
          mode={target.platform === "windows" ? "machines" : mode}
          busy={busyTarget === targetKey}
          selectedImage={selectedImage}
          onImageChange={setSelectedImage}
          onModeChange={setMode}
          onOpenConsole={onOpenConsole}
          onBusyChange={setTargetBusy}
          reloadTargets={targets.reload}
        />
      )}
      <aside className="ss-vm-dock__profiles" aria-label="SSD 프로파일">
        <h3><Snowflake size={15} aria-hidden />SSD 프로파일 <Badge tone="subtle">예정</Badge></h3>
        <p>실제 SSD 응답을 프로파일로 저장하고 여러 VM에 적용하는 기능을 준비 중입니다.</p>
      </aside>
    </section>
  );
}

interface VmTargetDockProps {
  target: VmTarget;
  mode: "machines" | "raw";
  busy: boolean;
  selectedImage: string;
  onImageChange: (image: string) => void;
  onModeChange: (mode: "machines" | "raw") => void;
  onOpenConsole: OpenConsole;
  onBusyChange: (busy: boolean) => void;
  reloadTargets: () => void;
}

function VmTargetDock({ target, mode, busy, selectedImage, onImageChange, onModeChange, onOpenConsole, onBusyChange, reloadTargets }: VmTargetDockProps) {
  const api = useApi();
  const targetId = target.id;
  const windowsHost = target.platform === "windows";
  const [result, setResult] = useState<StatusResult | null>(null);
  const [checking, setChecking] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [operation, setOperation] = useState<string | null>(null);
  const [operationError, setOperationError] = useState<{ title: string; error: unknown } | null>(null);
  const [shutdownRequested, setShutdownRequested] = useState<string | null>(null);
  const [dialog, setDialog] = useState<VmDialog | null>(null);
  const inFlight = useRef(false);
  const poll = useRef<AbortController | null>(null);

  useEffect(() => {
    if (busy || operation !== null) return;
    const controller = new AbortController();
    poll.current = controller;
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function checkStatus() {
      try {
        const status = verifyTarget(await api.getVmStatus(targetId, signal), targetId);
        if (!signal.aborted) setResult({ status, error: null });
      } catch (error) {
        if (!signal.aborted) setResult({ status: null, error });
      } finally {
        if (!signal.aborted) {
          setChecking(false);
          timer = setTimeout(() => void checkStatus(), VM_POLL_INTERVAL_MS);
        }
      }
    }

    void checkStatus();
    return () => {
      controller.abort();
      clearTimeout(timer);
      poll.current = null;
    };
  }, [api, targetId, refresh, busy, operation]);

  function refreshStatus() {
    poll.current?.abort();
    setChecking(true);
    setRefresh((count) => count + 1);
  }

  async function perform(
    key: string,
    title: string | null,
    request: () => Promise<VmStatus | void>,
  ): Promise<void> {
    if (inFlight.current) return;
    inFlight.current = true;
    onBusyChange(true);
    poll.current?.abort();
    setOperation(key);
    setOperationError(null);
    setShutdownRequested(null);
    try {
      const updated = await request();
      if (updated) {
        const verified = verifyTarget(updated, targetId);
        if (verified.state === "unknown") throw new Error(verified.message);
        setResult({ status: verified, error: null });
      }
    } catch (error) {
      // A lost response may follow a successful action. Check the target again before retrying.
      setResult(null);
      if (error instanceof ApiError && error.code === "environment_changed") reloadTargets();
      if (title === null) throw error;
      setOperationError({ title, error });
    } finally {
      inFlight.current = false;
      onBusyChange(false);
      setChecking(true);
      setOperation(null);
      setRefresh((count) => count + 1);
    }
  }

  const status = result?.status;
  const vmId = status?.state === "running" ? status.vm_id : null;
  const state = status?.state === "running" && !vmId ? "unknown" : status?.state ?? "unknown";
  const badge = STATE_BADGES[state];
  const machines = status?.machines ?? [];
  const nameCounts = new Map<string, number>();
  for (const { name } of machines) nameCounts.set(name, (nameCounts.get(name) ?? 0) + 1);
  const isos = status?.isos ?? [];
  const images = status?.images ?? [];
  const image = images.includes(selectedImage) ? selectedImage : "";
  const activeMachineId = vmId ? status?.machine_id : null;
  const activeMachine = machines.find(({ machine_id }) => machine_id === activeMachineId);
  const startMachine = dialog?.type === "physical-disk"
    ? machines.find(({ machine_id }) => machine_id === dialog.machine.machine_id)
    : undefined;
  const activeName = activeMachine?.name ?? status?.image ?? target.label;
  const available = !checking && !busy && operation === null;
  const known = available && state !== "unknown";
  const canStart = available && state === "stopped" && !!status?.qemu && !!status.accelerator;
  const supportsPhysicalDisks = !targetId.startsWith("wsl:");
  const diskLimit = Math.min(2048, Math.floor((status?.free_bytes ?? 0) / GIB));
  const canCreate = known && !!status?.qemu_img && isos.length > 0 && diskLimit >= 1;

  function canEdit(machineId: string) {
    return known && activeMachineId !== machineId && machines.some((machine) => machine.machine_id === machineId);
  }

  function canStartMachine(machine: VmMachine | undefined) {
    return canStart && !!machine && (!machine.force_tcg || !!status?.tcg)
      && (machine.guest !== "windows-server-2025" || !!status?.graphics);
  }

  function closeDialog() { setDialog(null); }

  function askPower(action: PowerConfirmation) {
    if (vmId) setDialog({ type: "power", vmId, name: activeName, action });
  }

  function confirmPower(confirmedVmId: string, action: PowerConfirmation) {
    if (!available || confirmedVmId !== vmId) throw new Error("실행 중인 VM을 다시 확인한 뒤 시도하세요.");
    return perform(action, null, () => action === "stop"
      ? api.stopVm(targetId, confirmedVmId)
      : api.powerVm(target, confirmedVmId, { action, confirmed: true }));
  }

  return (
    <>
      <div className="ss-vm-dock__row ss-vm-dock__status">
        <div className="ss-vm-dock__row" role="status">
          {checking && !result && !operationError ? <span>VM 상태 확인 중…</span> : <Badge tone={badge.tone}>{badge.label}</Badge>}
          {vmId && <strong>{activeName}</strong>}
          {status?.qemu_version && <span>{status.qemu_version}</span>}
          {status?.accelerator && state !== "unknown" && (
            <span className="ss-vm-dock__row">
              {state === "running" ? "실행 중 가속기" : "호스트 기본 가속기"}
              <Badge tone={status.accelerator === "tcg" ? "warning" : "subtle"}>{status.accelerator.toUpperCase()}</Badge>
            </span>
          )}
          {!windowsHost && status?.qemu && !status.graphics && <Badge tone="warning">시리얼 전용</Badge>}
          {status && state !== "unknown" && <span>여유 공간 {freeSpace(status.free_bytes)}</span>}
          {status?.message && <span>{status.message}</span>}
          {state === "unknown" && result && <span>상태를 다시 확인하면 VM을 관리할 수 있습니다.</span>}
        </div>
        <Button size="sm" variant="ghost" disabled={!available} onClick={refreshStatus}>상태 새로고침</Button>
      </div>
      {result?.error != null && <InlineError title="VM 상태를 조회하지 못했습니다" error={result.error} />}
      {operationError && <InlineError {...operationError} />}
      {windowsHost && (
        <p>Windows 호스트에서는 Python 3.12 이상과 사용자 전용 AF_UNIX 소켓을 지원하는 QEMU x64가 필요합니다. 검증 버전은 QEMU 11.2입니다. 새 디스크를 만들 때는 qemu-img도 필요합니다. WHPX를 사용할 수 없으면 TCG를 사용합니다.</p>
      )}
      {(vmId || mode === "raw") && (
        <div className="ss-vm-dock__row">
          <Button size="sm" busy={operation === "console"} disabled={!available || !vmId} onClick={() => {
            if (vmId) void perform("console", "시리얼 콘솔을 열지 못했습니다", () => onOpenConsole(targetId, vmId));
          }}>시리얼 콘솔 열기</Button>
          {vmId && status?.graphics && (
            <Button size="sm" disabled={!available} onClick={() => setDialog({
              type: "graphics", vmId, name: activeName, guest: activeMachine?.guest ?? "linux",
            })}>그래픽 콘솔 열기</Button>
          )}
          {vmId && activeMachineId ? (
            <>
              <Button size="sm" busy={operation === "shutdown"} disabled={!available} onClick={() => {
                void perform("shutdown", "종료 신호를 보내지 못했습니다", async () => {
                  const updated = await api.powerVm(target, vmId, { action: "shutdown" });
                  setShutdownRequested(vmId);
                  return updated;
                });
              }}>정상 종료</Button>
              <Button size="sm" disabled={!available} onClick={() => askPower("reset")}>리셋</Button>
              <Button size="sm" variant="danger" disabled={!available} onClick={() => askPower("force")}>강제 종료</Button>
              {status?.iso && (
                <Button size="sm" busy={operation === "eject"} disabled={!available} onClick={() => {
                  void perform("eject", "ISO를 분리하지 못했습니다", () => api.powerVm(target, vmId, { action: "eject" }));
                }}>ISO 분리</Button>
              )}
            </>
          ) : (
            <Button size="sm" variant="danger" disabled={!available || !vmId} onClick={() => askPower("stop")}>VM 전원 끄기</Button>
          )}
        </div>
      )}
      {vmId && status?.iso && <p>연결된 ISO · {status.iso}</p>}
      {vmId && status?.physical_disk && (
        <p className="ss-vm-disk-summary">
          <Badge tone="warning">원본 쓰기</Badge> 연결된 실제 디스크 · <code>{status.physical_disk.path}</code> · {[describeDisk(status.physical_disk), formatSize(status.physical_disk.size)].filter(Boolean).join(" · ")}
        </p>
      )}
      {vmId && shutdownRequested === vmId && <p role="status">종료 신호를 보냈습니다. 게스트가 종료하면 상태가 갱신됩니다.</p>}
      <div className="ss-vm-dock__row ss-vm-dock__toolbar">
        {!windowsHost && (
          <div className="ss-vm-dock__modes" role="group" aria-label="가상 머신 유형">
            <Button size="sm" variant={mode === "machines" ? "secondary" : "ghost"} aria-pressed={mode === "machines"} onClick={() => onModeChange("machines")}>영구 VM</Button>
            <Button size="sm" variant={mode === "raw" ? "secondary" : "ghost"} aria-pressed={mode === "raw"} onClick={() => onModeChange("raw")}>임시 이미지</Button>
          </div>
        )}
        {mode === "machines" && (
          <div className="ss-vm-dock__row">
            <Button size="sm" disabled={!known} onClick={() => setDialog({ type: "isos" })}>ISO 관리</Button>
            <Button size="sm" variant="primary" disabled={!canCreate} onClick={() => setDialog({ type: "create" })}>VM 만들기</Button>
          </div>
        )}
      </div>
      {mode === "machines" ? (
        <>
          {status && state !== "unknown" && isos.length === 0 && <p>ISO 관리에서 x86-64 BIOS 부팅용 설치 ISO를 추가하세요.</p>}
          {status && state !== "unknown" && !status.qemu_img && <p>VM을 만들려면 실행 대상에 qemu-img가 필요합니다.</p>}
          {status && state !== "unknown" && diskLimit < 1 && <p>VM을 만들려면 실행 대상에 1 GiB 이상의 여유 공간이 필요합니다.</p>}
          {status && state !== "unknown" && machines.length === 0 && <p>저장된 영구 VM이 없습니다.</p>}
          {machines.length > 0 && (
            <ul className="ss-vm-list" aria-label="영구 VM 목록">
              {machines.map((machine) => {
                const id = machine.machine_id;
                const edit = canEdit(id);
                const start = canStartMachine(machine);
                const label = nameCounts.get(machine.name) === 1 ? machine.name : `${machine.name} ${id.slice(0, 8)}`;
                return (
                  <li key={id} className="ss-vm-list__item">
                    <div className="ss-vm-list__main">
                      <div className="ss-vm-dock__row">
                        <strong>{machine.name}</strong>
                        {machineTag(machine)}
                        {id === activeMachineId && <Badge tone="success">실행 중</Badge>}
                        {machine.force_tcg && <Badge tone="warning">TCG 강제 사용</Badge>}
                      </div>
                      <span className="ss-muted">
                        {VM_GUEST_LABELS[machine.guest ?? "linux"]} · {machine.cpus} vCPU · {machine.memory_mb} MiB · {machine.disk_gb} GiB · {machine.boot === "iso" ? "ISO 우선" : "디스크 우선"}
                      </span>
                      {machine.iso && <span className="ss-muted">{machine.iso}</span>}
                      {machine.force_tcg && state === "stopped" && !status?.tcg && (
                        <span className="ss-muted">이 호스트에서 TCG를 사용할 수 없습니다.</span>
                      )}
                    </div>
                    <div className="ss-vm-dock__row">
                      <Button size="sm" variant="primary" aria-label={`${label} 시작`} busy={operation === `start:${id}`} disabled={!start} onClick={() => {
                        void perform(`start:${id}`, "가상 머신을 시작하지 못했습니다", () => api.startVmMachine(target, id));
                      }}>시작</Button>
                      {supportsPhysicalDisks && (
                        <Button size="sm" aria-label={`${label} 실제 디스크 연결 후 시작`} disabled={!start} onClick={() => setDialog({ type: "physical-disk", machine })}>
                          실제 디스크 연결 후 시작
                        </Button>
                      )}
                      <Button size="sm" aria-label={`${label} 설정`} disabled={!edit} onClick={() => setDialog({ type: "edit", machine })}>설정</Button>
                      <Button size="sm" variant="ghost" aria-label={`${label} 삭제`} disabled={!edit} onClick={() => setDialog({ type: "delete", machine })}>삭제</Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      ) : (
        <>
          <div className="ss-vm-dock__fields ss-vm-dock__target">
            <Field label="게스트 이미지">
              <select className="ss-select" value={status?.image ?? image} onChange={(event) => onImageChange(event.target.value)} disabled={!known || state !== "stopped" || !images.length}>
                <option value="">{images.length ? "이미지 선택" : "사용 가능한 이미지 없음"}</option>
                {status?.image && !images.includes(status.image) && <option>{status.image}</option>}
                {images.map((name) => <option key={name}>{name}</option>)}
              </select>
            </Field>
            <Button size="sm" variant="primary" busy={operation === "start"} disabled={!canStart || !image} onClick={() => {
              void perform("start", "가상 머신을 시작하지 못했습니다", () => api.startVm(target, image));
            }}>VM 시작</Button>
          </div>
          {state === "stopped" && (
            <p>
              실행 대상의 <code>~/.local/share/ssd-studio/vm/images/</code>에 x86-64 BIOS 부팅용{" "}
              <code>.raw</code> 또는 <code>.img</code> 파일을 두고 게스트의 시리얼 콘솔을 <code>ttyS0</code>로 설정하세요.
              게스트 디스크의 변경 사항은 VM을 끄면 사라집니다.
            </p>
          )}
          {vmId && status?.image && <p>시리얼 콘솔이 비어 있으면 Enter를 눌러 보세요.</p>}
        </>
      )}
      {(dialog?.type === "create" || dialog?.type === "edit") && (
        <VmMachineDialog
          machine={dialog.type === "edit" ? dialog.machine : undefined}
          isos={isos}
          diskLimit={diskLimit}
          graphics={!!status?.graphics}
          windowsHost={windowsHost}
          available={dialog.type === "edit" ? canEdit(dialog.machine.machine_id) : canCreate}
          onClose={closeDialog}
          onSave={(input) => {
            if (dialog.type === "create") return perform("create", null, () => api.createVmMachine(target, input));
            const { disk_gb: _diskGb, guest: _guest, ...settings } = input;
            return perform("edit", null, () => api.updateVmMachine(target, dialog.machine.machine_id, settings));
          }}
        />
      )}
      {dialog?.type === "physical-disk" && (
        <VmPhysicalDiskDialog
          target={target}
          machine={dialog.machine}
          available={canStartMachine(startMachine)}
          onTargetChanged={reloadTargets}
          onClose={closeDialog}
          onStart={(diskId) => {
            const id = dialog.machine.machine_id;
            if (!supportsPhysicalDisks || !canStartMachine(startMachine)) {
              throw new Error("가상 머신 상태를 다시 확인한 뒤 시도하세요.");
            }
            return perform(`start:${id}`, null, () => api.startVmMachine(target, id, { physical_disk_id: diskId, confirmed: true }));
          }}
        />
      )}
      {dialog?.type === "delete" && (
        <ConfirmDialog
          title="가상 머신 삭제"
          tone="danger"
          confirmLabel="VM 삭제"
          message={<p><strong>{dialog.machine.name}</strong> {machineTag(dialog.machine)} ({dialog.machine.disk_gb} GiB, {target.label})의 관리 디스크와 설정을 삭제합니다. 디스크의 데이터를 복구할 수 없습니다.</p>}
          onClose={closeDialog}
          onConfirm={() => {
            if (!canEdit(dialog.machine.machine_id)) throw new Error("이 VM을 삭제하기 전에 실행 상태를 확인하세요.");
            const current = machines.find((item) => item.machine_id === dialog.machine.machine_id);
            if (current?.name !== dialog.machine.name || current.disk_gb !== dialog.machine.disk_gb) {
              throw new Error("VM 정보가 변경되었습니다. 목록에서 다시 선택하세요.");
            }
            return perform("delete", null, () => api.deleteVmMachine(target, dialog.machine.machine_id));
          }}
        />
      )}
      {dialog?.type === "isos" && (
        <VmIsoDialog
          target={target}
          available={known}
          status={status}
          onRefresh={refreshStatus}
          onTargetChanged={reloadTargets}
          onClose={closeDialog}
          onRemove={(name) => {
            if (!known || status?.iso === name || machines.some((machine) => machine.iso === name)) {
              throw new Error("ISO를 삭제하기 전에 모든 VM에서 분리하세요.");
            }
            return perform("deleteISO", null, () => api.deleteVmIso(target, name));
          }}
        />
      )}
      {dialog?.type === "power" && (
        <ConfirmDialog
          title={POWER_CONFIRMATIONS[dialog.action].title}
          tone="danger"
          confirmLabel={POWER_CONFIRMATIONS[dialog.action].label}
          message={<p><strong>{dialog.name}</strong>의 {POWER_CONFIRMATIONS[dialog.action].warning}</p>}
          onClose={closeDialog}
          onConfirm={() => confirmPower(dialog.vmId, dialog.action)}
        />
      )}
      {dialog?.type === "graphics" && (
        <VmGraphicsDialog target={target} vmId={dialog.vmId} name={dialog.name} guest={dialog.guest} available={vmId === dialog.vmId && !!status?.graphics} onClose={closeDialog} />
      )}
    </>
  );
}
