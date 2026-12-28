import { Snowflake } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ApiError, type VmGuest, type VmMachine, type VmRun, type VmStatus, type VmTarget } from "../../api";
import type { VmTab } from "../../state/selection";
import { useBootstrap } from "../../state/catalog";
import { useStudioEvents } from "../../state/events";
import { useApi } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { ConfirmDialog } from "../ui/Dialog";
import { Badge, InlineError } from "../ui/Feedback";
import { Field } from "../ui/Field";
import { LoadingBlock } from "../ui/Spinner";
import { describeDisk, formatSize } from "./disks";
import { SsdProfilesDialog } from "./SsdProfilesDialog";
import { terminalPanelId, terminalTabId } from "./TerminalTabs";
import { VmGraphicsDialog } from "./VmGraphicsDialog";
import { VmIsoDialog } from "./VmIsoDialog";
import { VM_GUEST_LABELS, VmMachineDialog } from "./VmMachineDialog";
import { VmPhysicalDiskDialog } from "./VmPhysicalDiskDialog";
import { VmSsdProfileDialog } from "./VmSsdProfileDialog";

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
  | { type: "edit" | "delete" | "physical-disk" | "nvme" | "ssd-profile"; machine: VmMachine }
  | { type: "isos" }
  | { type: "graphics"; vmId: string; name: string; guest: VmGuest }
  | { type: "power"; vmId: string; name: string; action: PowerConfirmation };

interface StatusResult {
  status: VmStatus | null;
  error: unknown;
}

interface VmViewProps {
  tab?: VmTab;
  createRequested?: boolean;
  onCreatedDialog?: () => void;
  onOpenVm?: (tab: VmTab) => void;
  onOpenSsh?: (target: VmTarget) => void;
  onOpenConsole: (targetId: string, vmId: string, version?: string | null) => Promise<void>;
}

function attachedControllers(run: VmRun) {
  return run.nvme_controllers?.length ? run.nvme_controllers : run.nvme_controller ? [run.nvme_controller] : [];
}

function attachedDisks(run: VmRun) {
  return run.physical_disks?.length ? run.physical_disks : run.physical_disk ? [run.physical_disk] : [];
}

function vmRuns(status?: VmStatus | null): VmRun[] {
  if (!status) return [];
  if (status.instances) return status.instances;
  if (status.state !== "running" || !status.vm_id) return [];
  return [{ ...status, state: "running", serial: true }];
}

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

function SsdProfileManager() {
  const enabled = useBootstrap().features.freeze_dry;
  const [open, setOpen] = useState(false);
  return (
    <aside className="ss-vm-dock__profiles" aria-label="SSD 프로파일">
      <div className="ss-vm-dock__row ss-vm-dock__status">
        <h3><Snowflake size={15} aria-hidden />SSD 프로파일 {!enabled && <Badge tone="subtle">예정</Badge>}</h3>
        {enabled && <Button size="sm" onClick={() => setOpen(true)}>SSD 프로파일 관리</Button>}
      </div>
      <p>{enabled ? "NVMe 응답을 수집하거나 직접 정의해 재생을 검사합니다. VM 연결에는 동결건조 확장을 지원하는 Linux 호스트의 QEMU가 필요합니다."
        : "실제 SSD 응답을 프로파일로 저장하고 여러 VM에 적용하는 기능을 준비 중입니다."}</p>
      {enabled && open && <SsdProfilesDialog onClose={() => setOpen(false)} />}
    </aside>
  );
}

export function VmDock({ active, ...view }: { active: boolean } & VmViewProps) {
  const { tab, createRequested } = view;
  const api = useApi();
  const targets = useResource(active ? "vm-targets" : null, (signal) => api.listVmTargets(signal));
  useStudioEvents(["environments_changed"], targets.reload);
  const [selectedTarget, setSelectedTarget] = useState<VmTarget | null>(null);
  const [selectedImage, setSelectedImage] = useState("");
  const [mode, setMode] = useState<"machines" | "raw">("machines");
  const [busyTargets, setBusyTargets] = useState<ReadonlySet<string>>(() => new Set());
  const selection = tab?.target ?? selectedTarget;
  const target = targets.data?.find((item) =>
    item.id === selection?.id && item.target_version === selection.target_version
  );
  const targetKey = target ? JSON.stringify([target.id, target.target_version]) : null;

  useEffect(() => {
    if (!tab && selectedTarget && targets.data && !target) {
      setSelectedTarget(null);
      setSelectedImage("");
    }
  }, [tab, selectedTarget, target, targets.data]);

  function setTargetBusy(busy: boolean) {
    if (!targetKey) return;
    setBusyTargets((previous) => {
      const next = new Set(previous);
      if (busy) next.add(targetKey);
      else next.delete(targetKey);
      return next;
    });
  }

  useEffect(() => {
    if (createRequested) setMode("machines");
  }, [createRequested]);

  if (!active) return null;

  return (
    <section className="ss-vm-dock" aria-label={tab ? undefined : "가상 머신 관리"}
      role={tab ? "tabpanel" : undefined} id={tab && terminalPanelId(tab.id)}
      aria-labelledby={tab && terminalTabId(tab.id)}>
      <header className="ss-vm-dock__header">
        <h2>{tab ? `VM ${tab.name} · ${target?.label ?? tab.target.label} (${tab.target.id})` : "가상 머신 관리"}</h2>
        <p>{createRequested ? "새 가상 머신을 만들 호스트를 선택하세요. 설치 ISO가 없으면 먼저 ISO 관리에서 추가하세요."
          : "콘솔이나 탭을 닫아도 VM은 계속 실행됩니다."}</p>
      </header>
      {tab && targets.data && !target && <p role="alert">호스트 설정이 바뀌었습니다. 가상 머신 관리에서 대상을 다시 선택하세요.</p>}
      {!targets.data && targets.status === "loading" && <LoadingBlock>실행 대상을 불러오는 중…</LoadingBlock>}
      {targets.error != null && (
        <InlineError title="실행 대상을 불러오지 못했습니다" error={targets.error} onRetry={targets.reload} />
      )}
      {targets.data?.length === 0 && (
        <p>사용할 수 있는 실행 대상이 없습니다. 로컬 Linux 또는 Windows, WSL2, SSH로 등록한 Linux 또는 Windows 호스트를 사용하세요.</p>
      )}
      {!tab && targets.data && targets.data.length > 0 && (
        <Field label="VM 실행 대상">
          <select
            className="ss-select"
            value={target?.id ?? ""}
            disabled={targetKey !== null && busyTargets.has(targetKey)}
            onChange={(event) => {
              setSelectedTarget(targets.data?.find((item) => item.id === event.target.value) ?? null);
              setSelectedImage("");
            }}
          >
            <option value="">실행 대상 선택</option>
            {targets.data.map(({ id, label, platform }) => (
              <option key={id} value={id}>{label} · {platform === "windows" ? "Windows" : "Linux"} · {id}</option>
            ))}
          </select>
        </Field>
      )}
      {target && targetKey && (
        <VmTargetDock
          key={targetKey}
          target={target}
          mode={target.platform === "windows" ? "machines" : mode}
          busy={busyTargets.has(targetKey)}
          selectedImage={selectedImage}
          onImageChange={setSelectedImage}
          onModeChange={setMode}
          {...view}
          onBusyChange={setTargetBusy}
          reloadTargets={targets.reload}
        />
      )}
      {!tab && <SsdProfileManager />}
    </section>
  );
}

interface VmTargetDockProps extends VmViewProps {
  target: VmTarget;
  mode: "machines" | "raw";
  busy: boolean;
  selectedImage: string;
  onImageChange: (image: string) => void;
  onModeChange: (mode: "machines" | "raw") => void;
  onBusyChange: (busy: boolean) => void;
  reloadTargets: () => void;
}

function VmTargetDock({ target, mode, busy, selectedImage, onImageChange, onModeChange, onOpenConsole, onOpenSsh, tab, onOpenVm, createRequested, onCreatedDialog, onBusyChange, reloadTargets }: VmTargetDockProps) {
  const api = useApi();
  const targetId = target.id;
  const freezeDry = useBootstrap().features.freeze_dry;
  const windowsHost = target.platform === "windows";
  const [result, setResult] = useState<StatusResult | null>(null);
  const [checking, setChecking] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [operation, setOperation] = useState<string | null>(null);
  const [operationError, setOperationError] = useState<{ title: string; error: unknown } | null>(null);
  const [shutdownRequested, setShutdownRequested] = useState<ReadonlySet<string>>(() => new Set());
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
        const status = verifyTarget(await api.getVmStatus(target, signal), targetId);
        if (!signal.aborted) setResult({ status, error: null });
      } catch (error) {
        if (!signal.aborted) {
          setResult({ status: null, error });
          if (error instanceof ApiError && error.code === "environment_changed") reloadTargets();
        }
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
  }, [api, target, targetId, refresh, busy, operation]);

  function refreshStatus() {
    poll.current?.abort();
    setChecking(true);
    setRefresh((count) => count + 1);
  }

  async function perform(
    key: string,
    title: string | null,
    request: () => Promise<VmStatus | void>,
    scope: "host" | "instance" = "host",
  ): Promise<void> {
    if (inFlight.current) return;
    inFlight.current = true;
    onBusyChange(true);
    poll.current?.abort();
    setOperation(key);
    setOperationError(null);
    try {
      const updated = await request();
      if (updated) {
        const verified = verifyTarget(updated, targetId);
        // The host skips shared changes if any instance cannot be verified.
        if (verified.state === "unknown" && (scope === "host" || !verified.instances?.length)) {
          throw new Error(verified.message);
        }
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
  const runs = vmRuns(status);
  const running = runs.filter((run) => run.state === "running" && run.vm_id);
  const state = status?.state === "running" && !running.length ? "unknown" : status?.state ?? "unknown";
  const allMachines = status?.machines ?? [];
  const machines = tab ? allMachines.filter((machine) => machine.machine_id === tab.machineId) : allMachines;
  const extra = running.filter((run) => !allMachines.some((m) => m.machine_id === run.machine_id)
    && (!tab || (tab.machineId ? tab.machineId === run.machine_id : tab.vmId === run.vm_id)));
  const hostGraphics = status?.host_graphics ?? status?.graphics;
  const hostAccel = status?.host_accelerator === undefined ? status?.accelerator : status.host_accelerator;
  const badge = STATE_BADGES[state];
  const nameCounts = new Map<string, number>();
  for (const { name } of machines) nameCounts.set(name, (nameCounts.get(name) ?? 0) + 1);
  const isos = status?.isos ?? [];
  const images = status?.images ?? [];
  const image = images.includes(selectedImage) ? selectedImage : "";
  const startMachine = (dialog?.type === "physical-disk" || dialog?.type === "nvme" || dialog?.type === "ssd-profile")
    ? machines.find(({ machine_id }) => machine_id === dialog.machine.machine_id)
    : undefined;
  const available = !checking && !busy && operation === null;
  const known = available && state !== "unknown";
  const canStart = known && !!status?.qemu && !!hostAccel && !running.some((run) => run.legacy);
  const supportsProfiles = freezeDry && !windowsHost && !!status?.freeze_dry;
  const win11Block = windowsHost || targetId.startsWith("wsl:") || !status?.kvm || hostAccel !== "kvm" || !hostGraphics
    ? "Windows 11에는 그래픽을 지원하는 네이티브 Linux x86-64 KVM 호스트를 선택하세요."
    : status.windows11 ? status.windows11.blocked_reason : "Windows 11 지원을 확인할 수 없습니다. 호스트 구성을 확인하세요.";
  const supportsPhysicalDisks = !targetId.startsWith("wsl:") && !running.some((run) => attachedDisks(run).length || attachedControllers(run).length);
  const diskLimit = Math.min(2048, Math.floor((status?.free_bytes ?? 0) / GIB));
  const canCreate = known && !!status?.qemu_img && isos.length > 0 && diskLimit >= 1;

  function canEdit(machineId: string) {
    return known && !running.some((r) => r.machine_id === machineId) && machines.some((machine) => machine.machine_id === machineId);
  }

  function canStartMachine(machine: VmMachine | undefined) {
    return canStart && !!machine && (machine.guest !== "windows-11" || !win11Block) && canEdit(machine.machine_id) && (!machine.force_tcg || !!status?.tcg)
      && ((!machine.guest || machine.guest === "linux") || !!hostGraphics);
  }

  const canUseProfile = dialog?.type === "ssd-profile" && supportsProfiles && startMachine?.name === dialog.machine.name
    && startMachine.guest !== "windows-11" && canStartMachine(startMachine);

  function canAssign(machine: VmMachine | undefined) {
    const approved = machine?.guest === "windows-11" && !!machine.nvme_evidence && !machine.nvme_blocked_reason;
    return (machine?.guest === "windows-10" || approved) && !windowsHost && supportsPhysicalDisks
      && canStartMachine(machine) && !machine.iso && machine.boot === "disk"
      && !machine.force_tcg && status?.kvm && hostAccel === "kvm";
  }

  function closeDialog() { setDialog(null); }

  useEffect(() => { setDialog(null); }, [tab?.id]);
  useEffect(() => {
    if (createRequested && canCreate && !dialog) {
      setDialog({ type: "create" });
      onCreatedDialog?.();
    }
  }, [createRequested, canCreate, dialog, onCreatedDialog]);

  function openButton(name: string, machineId: string | null, vmId: string | null) {
    if (tab || !onOpenVm) return null;
    const id = "vm-" + encodeURIComponent(JSON.stringify([targetId, target.target_version, machineId, vmId]));
    return <Button size="sm" aria-label={`${name} 열기`} onClick={() =>
      onOpenVm({ id, target, name, machineId, vmId })}>열기</Button>;
  }

  function confirmPower(confirmedVmId: string, action: PowerConfirmation) {
    if (!available || !running.some((run) => run.vm_id === confirmedVmId)) throw new Error("실행 중인 VM을 다시 확인한 뒤 시도하세요.");
    return perform(action, null, () => action === "stop"
      ? api.stopVm(target, confirmedVmId)
      : api.powerVm(target, confirmedVmId, { action, confirmed: true }), "instance");
  }

  function controls(run: VmRun, activeName: string, activeMachine?: VmMachine) {
    const vmId = run.vm_id;
    if (!vmId) return null;
    function askPower(action: PowerConfirmation) {
      if (vmId) setDialog({ type: "power", vmId, name: activeName, action });
    }
    return <>
      <div className="ss-vm-dock__row">
        <Badge tone="success">실행 중</Badge>
        <code className="ss-muted" title={vmId}>실행 {vmId.slice(0, 8)}</code>
        {run.accelerator && <span>실행 중 가속기 <Badge tone="subtle">{run.accelerator.toUpperCase()}</Badge></span>}
        {run.message && (tab || run.message !== status?.message) && <span>{run.message}</span>}
      </div>
      {run.legacy && <p>이전 버전 VM을 먼저 종료해야 다른 VM을 시작할 수 있습니다.</p>}
      <div className="ss-vm-dock__row">
        <Button size="sm" busy={operation === `console:${vmId}`} disabled={!available || !run.serial} onClick={() => {
          void perform(`console:${vmId}`, "시리얼 콘솔을 열지 못했습니다", () => onOpenConsole(targetId, vmId, target.target_version));
        }}>시리얼 콘솔 열기</Button>
        {run.graphics && (
          <Button size="sm" disabled={!available} onClick={() => setDialog({
            type: "graphics", vmId, name: activeName, guest: activeMachine?.guest ?? "linux",
          })}>그래픽 콘솔 열기</Button>
        )}
        <Button size="sm" busy={operation === `shutdown:${vmId}`} disabled={!available} onClick={() => {
          void perform(`shutdown:${vmId}`, "종료 신호를 보내지 못했습니다", async () => {
            const updated = await api.powerVm(target, vmId, { action: "shutdown" });
            if (vmRuns(updated).some((r) => r.vm_id === vmId)) {
              setShutdownRequested((previous) => new Set(previous).add(vmId));
            }
            return updated;
          }, "instance");
        }}>정상 종료</Button>
        <Button size="sm" disabled={!available} onClick={() => askPower("reset")}>리셋</Button>
        {run.machine_id ? (
          <Button size="sm" variant="danger" disabled={!available} onClick={() => askPower("force")}>강제 종료</Button>
        ) : (
          <Button size="sm" variant="danger" disabled={!available} onClick={() => askPower("stop")}>VM 전원 끄기</Button>
        )}
        {run.iso && (
          <Button size="sm" busy={operation === `eject:${vmId}`} disabled={!available} onClick={() => {
            void perform(`eject:${vmId}`, "ISO를 분리하지 못했습니다", () => api.powerVm(target, vmId, { action: "eject" }), "instance");
          }}>ISO 분리</Button>
        )}
      </div>
      {run.iso && <p>연결된 ISO · {run.iso}</p>}
      {run.ssd_profile && <p className="ss-vm-disk-summary">
        <Badge tone="accent">SSD 프로파일</Badge> {run.ssd_profile.name} · 버전 <code title={run.ssd_profile.revision}>{run.ssd_profile.revision.slice(0, 12)}</code>
        {" · "}1 GiB 가상 NVMe · 쓰기 미보존
      </p>}
      {attachedControllers(run).map((item) => (
        <details key={item.id} className="ss-vm-disk-summary">
          <summary>
            <Badge tone="warning">NVMe PCIe 직접 연결</Badge> {item.controller} {item.bdf} · {item.model} · {item.serial}
            {" · "}시작 시 네임스페이스 {item.namespaces.length}개
          </summary>
          {item.subsysnqn && <p>{item.subsysnqn} · CNTLID {item.cntlid}</p>}
          <span className="ss-vm-namespaces">{item.namespaces.map((ns) => (
            <span key={ns.name}>{ns.name} · {ns.nsid ? "NSID " + ns.nsid + " · " : ""}{formatSize(ns.size)}</span>
          ))}</span>
          Windows 드라이버와 현재 구성은 게스트에서 확인하세요.
        </details>
      ))}
      {attachedDisks(run).map((disk, index) => (
        <p key={disk.id} className="ss-vm-disk-summary">
          <Badge tone="warning">원본 쓰기</Badge> 연결된 실제 디스크 · {disk.controllers?.length ? <>{disk.controllers.map((c) => c.path).join(", ")} → </> : null}
          <code>{disk.path}</code> · {[describeDisk(disk), formatSize(disk.size)].filter(Boolean).join(" · ")}
          {!!disk.alternate_paths?.length && <> · 함께 잠근 경로 {disk.alternate_paths.map((p) => p.path).join(", ")}</>}
          {" · "}게스트 일련번호 <code>SSD-STUDIO-DATA{index ? `-${index + 1}` : ""}</code>
        </p>
      ))}
      {shutdownRequested.has(vmId) && <p role="status">종료 신호를 보냈습니다. 게스트가 종료하면 상태가 갱신됩니다.</p>}
    </>;
  }

  return (
    <>
      <div className="ss-vm-dock__row ss-vm-dock__status">
        <div className="ss-vm-dock__row" role="status">
          {checking && !result && !operationError ? <span>VM 상태 확인 중…</span> : (
            state === "unknown" || (!tab && state === "stopped")
              ? <Badge tone={badge.tone}>{badge.label}</Badge>
              : !tab && <span>실행 중인 VM {running.length}대</span>
          )}
          {status?.qemu_version && <span>{status.qemu_version}</span>}
          {hostAccel && state !== "unknown" && (
            <span className="ss-vm-dock__row">
              호스트 기본 가속기
              <Badge tone={hostAccel === "tcg" ? "warning" : "subtle"}>{hostAccel.toUpperCase()}</Badge>
            </span>
          )}
          {!windowsHost && status?.qemu && !hostGraphics && <Badge tone="warning">시리얼 전용</Badge>}
          {status && state !== "unknown" && <span>여유 공간 {freeSpace(status.free_bytes)}</span>}
          {status?.message && (!tab || state === "unknown") && <span>{status.message}</span>}
          {state === "unknown" && result && <span>상태를 다시 확인하면 VM을 관리할 수 있습니다.</span>}
        </div>
        {onOpenSsh && (status?.error_code === "ssh_login_required" || status?.error_code === "ssh_public_key") && (
          <Button size="sm" variant="secondary" onClick={() => onOpenSsh(target)}>SSH 터미널 열기</Button>
        )}
        <Button size="sm" variant="ghost" disabled={!available} onClick={refreshStatus}>상태 새로고침</Button>
      </div>
      {result?.error != null && <InlineError title="VM 상태를 조회하지 못했습니다" error={result.error} />}
      {operationError && <InlineError {...operationError} />}
      {freezeDry && state !== "unknown" && (tab?.machineId || (!tab && mode === "machines")) && !supportsProfiles && (
        <p>{windowsHost ? "Windows 호스트는 SSD 프로파일 연결을 지원하지 않습니다."
          : "SSD 프로파일을 연결하려면 이 호스트에 동결건조 확장을 지원하는 QEMU가 필요합니다."}</p>
      )}
      {!tab && windowsHost && (
        <details className="ss-ssd-help">
          <summary>Windows 호스트 요구 사항</summary>
          <p>Python 3.12 이상과 사용자 전용 AF_UNIX 소켓을 지원하는 QEMU x64가 필요합니다(검증 버전 11.2).
            새 디스크 생성에는 qemu-img가 필요합니다. WHPX를 사용할 수 없으면 TCG를 사용합니다.</p>
        </details>
      )}
      {runs.filter((run) => run.state === "unknown").map((run, i) => <p key={i} role="status">
        {run.nvme_recovery && <><Badge tone="warning">{run.nvme_recovery === "failed" ? "NVMe 복구 실패" : "NVMe 복구 중"}</Badge>{" "}
          {allMachines.find((m) => m.machine_id === run.machine_id)?.name} · {attachedControllers(run).map((item) => item.bdf).join(", ")} · </>}
        {run.message}{run.nvme_recovery === "failed" && " · 호스트 관리자에게 실행 기록 확인과 복구를 요청하세요."}
      </p>)}
      {extra.map((run) => {
        const name = run.image ?? run.machine_id ?? target.label;
        return <article key={run.vm_id} className="ss-vm-list__item">
          <div className="ss-vm-list__main">
            <div className="ss-vm-dock__row"><strong>{name}</strong>
              {openButton(name, run.machine_id, run.machine_id ? null : run.vm_id)}
            </div>
            {controls(run, name)}
          </div>
        </article>;
      })}
      {tab && known && !machines.length && !extra.length &&
        <p>{tab.machineId ? "저장된 VM을 찾을 수 없습니다." : "임시 VM 실행이 종료되었습니다."}</p>}
      {!tab && (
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
      )}
      {!tab && mode === "machines" && (
        <>
          {status && state !== "unknown" && isos.length === 0 && <p>ISO 관리에서 게스트에 맞는 x86-64 설치 ISO를 추가하세요.</p>}
          {status && state !== "unknown" && !status.qemu_img && <p>VM을 만들려면 실행 대상에 qemu-img가 필요합니다.</p>}
          {status && state !== "unknown" && diskLimit < 1 && <p>VM을 만들려면 실행 대상에 1 GiB 이상의 여유 공간이 필요합니다.</p>}
          {status && state !== "unknown" && machines.length === 0 && <p>저장된 영구 VM이 없습니다.</p>}
        </>
      )}
      {!tab && mode === "raw" && (
        <>
          <div className="ss-vm-dock__fields ss-vm-dock__target">
            <Field label="게스트 이미지">
              <select className="ss-select" value={image} onChange={(event) => onImageChange(event.target.value)} disabled={!known || !images.length}>
                <option value="">{images.length ? "이미지 선택" : "사용 가능한 이미지 없음"}</option>
                {status?.image && !images.includes(status.image) && <option>{status.image}</option>}
                {images.map((name) => <option key={name}>{name}</option>)}
              </select>
            </Field>
            <Button size="sm" variant="primary" busy={operation === "start"} disabled={!canStart || !image || running.some((run) => run.image === image)} onClick={() => {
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
          {extra.some((r) => r.image) && <p>시리얼 콘솔이 비어 있으면 Enter를 눌러 보세요.</p>}
        </>
      )}
      {machines.length > 0 && (
        <ul className="ss-vm-list" aria-label="영구 VM 목록">
          {machines.map((machine) => {
            const id = machine.machine_id;
            const run = running.find((r) => r.machine_id === id);
            const edit = canEdit(id);
            const start = canStartMachine(machine);
            const label = nameCounts.get(machine.name) === 1 ? machine.name : `${machine.name} ${id.slice(0, 8)}`;
            return (
              <li key={id} className="ss-vm-list__item">
                <div className="ss-vm-list__main">
                  <div className="ss-vm-dock__row">
                    <strong>{machine.name}</strong>
                    {machineTag(machine)}
                    {!run && <Badge tone={state === "unknown" ? "warning" : "subtle"}>{state === "unknown" ? "확인 필요" : "전원 꺼짐"}</Badge>}
                    {openButton(machine.name, id, null)}
                    {machine.force_tcg && <Badge tone="warning">TCG 강제 사용</Badge>}
                  </div>
                  <span className="ss-muted">
                    {VM_GUEST_LABELS[machine.guest ?? "linux"]} · {machine.cpus} vCPU · {machine.memory_mb} MiB · {machine.disk_gb} GiB · {machine.boot === "iso" ? "ISO 우선" : "디스크 우선"}
                  </span>
                  {!run && machine.guest === "windows-11" && win11Block && <span className="ss-muted">{win11Block}</span>}
                  {!run && machine.guest === "windows-11" && !win11Block && (
                    <span className="ss-muted">NVMe 직접 연결 · {state === "unknown" ? "실행과 회수 상태를 다시 확인하세요."
                      : !supportsPhysicalDisks ? "다른 실제 장치 실행의 종료와 회수를 기다리세요."
                      : machine.iso ? "ISO를 분리하고 장치 없이 일반 시작한 뒤 정상 종료하세요."
                      : machine.nvme_blocked_reason ?? (machine.nvme_evidence
                        ? "연결할 때 Windows 부팅과 보안 설정을 직접 확인하세요."
                        : "관리자 승인 후 장치 없이 디스크 부팅과 정상 종료를 확인하세요.")}</span>
                  )}
                  {!run && machine.iso && <span className="ss-muted">설정 ISO · {machine.iso}</span>}
                  {!run && supportsProfiles && machine.guest === "windows-11" &&
                    <span className="ss-muted">Windows 11 VM은 SSD 프로파일 연결을 지원하지 않습니다.</span>}
                  {run && controls(run, machine.name, machine)}
                  {machine.force_tcg && state === "stopped" && !status?.tcg && (
                    <span className="ss-muted">이 호스트에서 TCG를 사용할 수 없습니다.</span>
                  )}
                </div>
                {!run && <div className="ss-vm-dock__row">
                  <Button size="sm" variant="primary" aria-label={`${label} 시작`} busy={operation === `start:${id}`} disabled={!start} onClick={() => {
                    void perform(`start:${id}`, "가상 머신을 시작하지 못했습니다", () => api.startVmMachine(target, id));
                  }}>시작</Button>
                  {supportsProfiles && machine.guest !== "windows-11" && (
                    <Button size="sm" aria-label={`${label} SSD 프로파일 연결 후 시작`} disabled={!start}
                      onClick={() => setDialog({ type: "ssd-profile", machine })}>SSD 프로파일 연결 후 시작</Button>
                  )}
                  {(!windowsHost && !targetId.startsWith("wsl:") && (machine.guest === "windows-11" || (machine.guest === "windows-10" && supportsPhysicalDisks))) && (
                    <>
                      <Button size="sm" aria-label={`${label} NVMe PCIe 직접 연결 후 시작`} disabled={!canAssign(machine)} onClick={() => setDialog({ type: "nvme", machine })}>
                        NVMe PCIe 직접 연결 후 시작
                      </Button>
                      {machine.guest === "windows-10" && (machine.iso || machine.force_tcg || !status?.kvm) && <span className="ss-muted">직접 연결에는 ISO 분리와 KVM 디스크 부팅이 필요합니다.</span>}
                    </>
                  )}
                  {machine.guest !== "windows-11" && supportsPhysicalDisks && (
                    <Button size="sm" aria-label={`${label} 실제 디스크 연결 후 시작`} disabled={!start} onClick={() => setDialog({ type: "physical-disk", machine })}>
                      실제 디스크 연결 후 시작
                    </Button>
                  )}
                  <Button size="sm" aria-label={`${label} 설정`} disabled={!edit} onClick={() => setDialog({ type: "edit", machine })}>설정</Button>
                  <Button size="sm" variant="ghost" aria-label={`${label} 삭제`} disabled={!edit} onClick={() => setDialog({ type: "delete", machine })}>삭제</Button>
                </div>}
              </li>
            );
          })}
        </ul>
      )}
      {(dialog?.type === "create" || dialog?.type === "edit") && (
        <VmMachineDialog
          machine={dialog.type === "edit" ? dialog.machine : undefined}
          isos={isos}
          diskLimit={diskLimit}
          graphics={!!hostGraphics}
          windowsHost={windowsHost}
          win11Block={win11Block}
          approved={[status?.windows11?.release, status?.windows11?.cpu].filter(Boolean).join(" · ")}
          available={dialog.type === "edit" ? canEdit(dialog.machine.machine_id) : canCreate}
          onClose={closeDialog}
          onSave={(input) => {
            if (dialog.type === "create") return perform("create", null, () => api.createVmMachine(target, input));
            const { disk_gb: _diskGb, guest: _guest, ...settings } = input;
            return perform("edit", null, () => api.updateVmMachine(target, dialog.machine.machine_id, settings));
          }}
        />
      )}
      {dialog?.type === "ssd-profile" && (
        <VmSsdProfileDialog target={target} machine={dialog.machine} available={canUseProfile} onClose={closeDialog}
          onStart={(profile) => {
            if (!canUseProfile) throw new Error("가상 머신과 호스트 지원 상태를 다시 확인하세요.");
            const id = dialog.machine.machine_id;
            return perform(`start:${id}`, null, () => api.startVmMachine(target, id, {
              ssd_profile_id: profile.id, ssd_profile_revision: profile.revision, confirmed: true,
            }));
          }}
        />
      )}
      {(dialog?.type === "physical-disk" || dialog?.type === "nvme") && (
        <VmPhysicalDiskDialog
          target={target}
          machine={dialog.machine}
          nvme={dialog.type === "nvme"}
          available={dialog.type === "nvme" ? !!canAssign(startMachine) && startMachine?.nvme_evidence === dialog.machine.nvme_evidence : canStartMachine(startMachine)}
          onTargetChanged={reloadTargets}
          onClose={closeDialog}
          onStart={(diskIds) => {
            const id = dialog.machine.machine_id;
            if (!supportsPhysicalDisks || !canStartMachine(startMachine) || (dialog.type === "nvme" && (!canAssign(startMachine) || startMachine?.nvme_evidence !== dialog.machine.nvme_evidence))) {
              throw new Error("가상 머신 상태를 다시 확인한 뒤 시도하세요.");
            }
            return perform(`start:${id}`, null, () => api.startVmMachine(target, id, dialog.type === "nvme"
              ? { nvme_controller_ids: diskIds, confirmed: true, win11_acceptance: dialog.machine.nvme_evidence }
              : { physical_disk_ids: diskIds, confirmed: true }));
          }}
        />
      )}
      {dialog?.type === "delete" && (
        <ConfirmDialog
          title="가상 머신 삭제"
          tone="danger"
          confirmLabel="VM 삭제"
          message={<p><strong>{dialog.machine.name}</strong> {machineTag(dialog.machine)} ({dialog.machine.disk_gb} GiB, {target.label})의 전용 가상 디스크와 설정{dialog.machine.guest === "windows-11" && ", UEFI 변수와 TPM 상태"}을 삭제합니다. ISO와 실제 디스크는 삭제되지 않습니다. 디스크의 데이터를 복구할 수 없습니다.</p>}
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
            if (!known || runs.some((run) => run.iso === name) || allMachines.some((machine) => machine.iso === name)) {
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
          message={<p><strong>{dialog.name}</strong> ({target.label}, 실행 {dialog.vmId.slice(0, 8)})의 {POWER_CONFIRMATIONS[dialog.action].warning}</p>}
          onClose={closeDialog}
          onConfirm={() => confirmPower(dialog.vmId, dialog.action)}
        />
      )}
      {dialog?.type === "graphics" && (
        <VmGraphicsDialog target={target} vmId={dialog.vmId} name={dialog.name} guest={dialog.guest} available={running.some((r) => r.vm_id === dialog.vmId && r.graphics)} onClose={closeDialog} />
      )}
    </>
  );
}
