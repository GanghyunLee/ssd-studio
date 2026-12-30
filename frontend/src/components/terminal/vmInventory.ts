import type { VmMachine, VmRun, VmStatus, VmTarget } from "../../api";
import type { VmTab } from "../../state/selection";

export function attachedControllers(run: VmRun) {
  return run.nvme_controllers?.length ? run.nvme_controllers : run.nvme_controller ? [run.nvme_controller] : [];
}

export function attachedDisks(run: VmRun) {
  return run.physical_disks?.length ? run.physical_disks : run.physical_disk ? [run.physical_disk] : [];
}

export function vmRuns(status?: VmStatus | null): VmRun[] {
  if (!status) return [];
  if (status.instances) return status.instances;
  if (status.state !== "running" || !status.vm_id) return [];
  return [{ ...status, state: "running", serial: true }];
}

// Keep the first match, as with Array.find. Temporary runs have no machine ID.
function byMachine<T extends { machine_id: string | null }>(items: T[]) {
  const index = new Map<string, T>();
  for (const item of items) {
    if (item.machine_id !== null && !index.has(item.machine_id)) index.set(item.machine_id, item);
  }
  return index;
}

export function vmInventory(status: VmStatus | null | undefined, target: VmTarget, tab?: VmTab) {
  const runs = vmRuns(status);
  const running = runs.filter((run) => run.state === "running" && run.vm_id);
  const state = status?.state === "running" && !running.length ? "unknown" : status?.state ?? "unknown";
  const allMachines = status?.machines ?? [];
  const machineById = byMachine(allMachines);
  const runByMachine = byMachine(running);
  const machines = tab ? allMachines.filter((machine) => machine.machine_id === tab.machineId) : allMachines;
  const extra = running.filter((run) => (run.machine_id === null || !machineById.has(run.machine_id))
    && (!tab || (tab.machineId ? tab.machineId === run.machine_id : tab.vmId === run.vm_id)));
  const nameCounts = new Map<string, number>();
  for (const { name } of machines) nameCounts.set(name, (nameCounts.get(name) ?? 0) + 1);

  const windowsHost = target.platform === "windows";
  const wsl = target.id.startsWith("wsl:");
  const hostGraphics = status?.host_graphics ?? status?.graphics;
  const hostAccel = status?.host_accelerator === undefined ? status?.accelerator : status.host_accelerator;
  const win11Block = windowsHost || wsl || !status?.kvm || hostAccel !== "kvm" || !hostGraphics
    ? "Windows 11에는 그래픽을 지원하는 네이티브 Linux x86-64 KVM 호스트를 선택하세요."
    : status.windows11 ? status.windows11.blocked_reason : "Windows 11 지원을 확인할 수 없습니다. 호스트 구성을 확인하세요.";
  const supportsPhysicalDisks = !wsl && !running.some((run) => attachedDisks(run).length || attachedControllers(run).length);
  const diskLimit = Math.min(2048, Math.floor((status?.free_bytes ?? 0) / 2 ** 30));
  const startable = !!status?.qemu && !!hostAccel && !running.some((run) => run.legacy);
  return {
    status, tab, runs, running, state, machineById, runByMachine, machines, extra, nameCounts,
    windowsHost, hostGraphics, hostAccel, supportsPhysicalDisks, win11Block, diskLimit, startable,
  };
}

export function vmActions(inventory: ReturnType<typeof vmInventory>, available: boolean) {
  const { status, tab, state, machineById, runByMachine, windowsHost, hostGraphics, hostAccel,
    supportsPhysicalDisks, win11Block, diskLimit, startable } = inventory;
  const known = available && state !== "unknown";
  const canStart = known && startable;
  const canCreate = known && !!status?.qemu_img && status.isos.length > 0 && diskLimit >= 1;

  function canEdit(machineId: string) {
    return known && (!tab || tab.machineId === machineId) && machineById.has(machineId) && !runByMachine.has(machineId);
  }

  function canStartMachine(machine: VmMachine | undefined) {
    return canStart && !!machine && (machine.guest !== "windows-11" || !win11Block) && canEdit(machine.machine_id) && (!machine.force_tcg || !!status?.tcg)
      && ((!machine.guest || machine.guest === "linux") || !!hostGraphics);
  }

  function canAssign(machine: VmMachine | undefined) {
    const approved = machine?.guest === "windows-11" && !!machine.nvme_evidence && !machine.nvme_blocked_reason;
    return (machine?.guest === "windows-10" || approved) && !windowsHost && supportsPhysicalDisks
      && canStartMachine(machine) && !machine.iso && machine.boot === "disk"
      && !machine.force_tcg && status?.kvm && hostAccel === "kvm";
  }

  return { known, canStart, canCreate, canEdit, canStartMachine, canAssign };
}
