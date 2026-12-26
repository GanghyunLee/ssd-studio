import type { Disk, DiskInventory } from "../../api";

/** Name lookup over a disk list, for display only (the server decides, §7.3, §7.5). */
export interface DiskIndex {
  /** Comparison key (Windows names ignore case and slash direction). */
  key: (name: string) => string;
  /** The disks a name is on: disk, partition, link, drive letter, NVMe controller, dm/md device. */
  resolve: (name: string) => Disk[];
  /** The system disks among them. */
  system: (name: string) => Disk[];
}

export const windowsKey = (name: string) =>
  name.trim().toLowerCase().replace(/\//g, "\\").replace(/^\\\\\?\\/, "\\\\.\\");
const posixKey = (name: string) => name.trim();

/**
 * A list with `error` knows no names. `gitbash`: also the Git Bash names (/dev/sdX) of a Windows
 * list, which the server uses only for Git Bash terminals.
 */
export function diskIndex(inventory: DiskInventory | null | undefined, gitbash = false): DiskIndex {
  const key = inventory?.platform === "windows" ? windowsKey : posixKey;
  const names = new Map<string, Disk[]>();
  const add = (name: string | null | undefined, disks: Disk[]) => {
    if (!name) return;
    const known = names.get(key(name)) ?? [];
    names.set(key(name), [...new Set([...known, ...disks])]);
  };
  if (inventory && !inventory.error) {
    for (const disk of inventory.disks) {
      const windows = inventory.platform === "windows" && disk.number !== null;
      const diskName = gitbash ? disk.gitbash_path : null;
      for (const name of [disk.path, diskName, windows ? `disk:${disk.number}` : null, ...disk.by_id, ...disk.aliases]) {
        add(name, [disk]);
      }
      for (const part of disk.partitions) {
        const letter = part.drive_letter;
        const partName = gitbash ? part.gitbash_path : null;
        for (const name of [part.path, partName, letter, letter && `\\\\.\\${letter}`, ...part.aliases]) {
          add(name, [disk]);
        }
      }
      for (const controller of disk.nvme?.controllers ?? []) add(controller.path, [disk]);
    }
    // dm/md devices may sit on other dm/md devices: resolve them once their parents are known.
    let pending = inventory.stacked;
    for (let round = 0; round <= inventory.stacked.length && pending.length > 0; round++) {
      pending = pending.filter((device) => {
        const parents = device.parents.map((parent) => names.get(key(parent)));
        if (parents.some((disks) => disks === undefined)) return true;
        for (const name of [device.path, device.kname_path, ...device.aliases]) add(name, parents.flat() as Disk[]);
        return false;
      });
    }
  }
  const resolve = (name: string) => names.get(key(name)) ?? [];
  return { key, resolve, system: (name) => resolve(name).filter((disk) => disk.system) };
}

export function describeDisk({ model, serial }: { model: string | null; serial: string | null }): string {
  return [model, serial && `S/N ${serial}`].filter(Boolean).join(" · ");
}

/** Decimal units, as drive capacities are sold. */
export function formatSize(bytes: number | null): string | null {
  if (bytes === null) return null;
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${unit === 0 ? value : value.toFixed(value < 10 ? 2 : 1)} ${units[unit]}`;
}

/** Local "HH:MM:SS". */
export function formatTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return [date.getHours(), date.getMinutes(), date.getSeconds()].map((part) => String(part).padStart(2, "0")).join(":");
}
