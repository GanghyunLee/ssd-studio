import type { Disk, DiskInventory } from "../../api";

export interface DiskGroup {
  disks: Disk[];
  inferred: boolean;
}

export function usableId(value: string | null | undefined) {
  const id = value?.trim();
  return id && !/^(?:unknown|none|null|n\/a|default string|(?:0x)?0+|[-_. ]+)$/i.test(id) ? id : null;
}

/** Display only. Keep every OS disk (including its own system flag) in inventory order. */
export function groupDisks({ disks, stacked }: DiskInventory): DiskGroup[] {
  const groups = new Map(disks.map((disk) => [disk.path, { disks: [disk], inferred: false }]));
  const first = new Map<string, string>();

  // A namespace with paths through two controllers can join two previously separate groups.
  function link(path: string, key: string, inferred = false) {
    const group = groups.get(path);
    if (!group) return;
    const previous = first.get(key);
    if (!previous) {
      first.set(key, path);
      return;
    }
    const target = groups.get(previous)!;
    if (target === group) return;
    target.inferred ||= inferred || group.inferred;
    for (const disk of group.disks) groups.set(disk.path, target);
    target.disks.push(...group.disks);
  }

  for (const device of stacked) {
    if (device.type === "mpath") {
      for (const parent of device.parents) link(parent, "mpath:" + device.path);
    }
  }
  for (const disk of disks) {
    const { path, nvme } = disk;
    if (nvme?.subsystem) link(path, "subsystem:" + nvme.subsystem);
    const nqn = usableId(nvme?.subsysnqn);
    if (nqn) link(path, "nqn:" + nqn);
    for (const controller of nvme?.controllers ?? []) link(path, "controller:" + controller.path);
    const wwn = usableId(disk.wwn);
    if (wwn) link(path, "wwn:" + wwn.toLowerCase());
  }
  // Infer missing topology only when the serial does not point to multiple known subsystems.
  const candidates = new Map<string, Disk[]>();
  for (const disk of disks) {
    const model = usableId(disk.model);
    const serial = usableId(disk.serial);
    if (!model || !serial) continue;
    const key = JSON.stringify([model, serial]);
    if (!candidates.has(key)) candidates.set(key, []);
    candidates.get(key)!.push(disk);
  }
  for (const [key, members] of candidates) {
    const known = members.filter(({ nvme }) => nvme?.subsystem || usableId(nvme?.subsysnqn));
    if (new Set(known.map((disk) => groups.get(disk.path))).size > 1) continue;
    for (const disk of members) link(disk.path, key, true);
  }

  const ordered = [...new Set(groups.values())];
  const order = new Map(disks.map((disk, i) => [disk, i]));
  for (const group of ordered) group.disks.sort((a, b) => order.get(a)! - order.get(b)!);
  return ordered;
}
