import type { Disk, DiskInventory } from "../../api";
import { usableId } from "./diskGroups";
import { windowsKey } from "./disks";

export type DiskChange =
  | { kind: "added" | "removed" }
  | { kind: "moved" | "replaced"; before: Disk; inferred: boolean };

function identity(disk: Disk, windows: boolean) {
  const model = usableId(disk.model);
  const serial = usableId(disk.serial);
  const id = usableId(disk.wwn)?.toLowerCase().replace(/^0x/, "");
  return {
    disk,
    path: windows ? windowsKey(disk.path) : disk.path,
    wwn: id && !/^(?:(?:eui|naa|uuid)\.)?[0.:_\s{}-]+$/.test(id) ? id : null,
    pair: model && serial ? JSON.stringify([model, serial]) : null,
  };
}

type Entry = ReturnType<typeof identity>;
type Key = "wwn" | "pair";

// Null marks a duplicate. Never promote a duplicate to unique after matching other rows.
function index(entries: Entry[], key: Key) {
  const byId = new Map<string, Entry | null>();
  for (const entry of entries) {
    const id = entry[key];
    if (id) byId.set(id, byId.has(id) ? null : entry);
  }
  return byId;
}

/** Display only. Keys are the actual rows in the two snapshots (previous rows for removals). */
export function diskChanges(current: DiskInventory): Map<Disk, DiskChange> {
  const changes = new Map<Disk, DiskChange>();
  const previous = current.previous_success;
  if (!previous || previous.error || current.error || previous.machine !== current.machine ||
      previous.version >= current.version) return changes;

  const windows = current.platform === "windows";
  const old = previous.disks.map((disk) => identity(disk, windows));
  const next = current.disks.map((disk) => identity(disk, windows));
  const remaining = new Map(old.map((entry) => [entry.path, entry]));
  const pending = new Set(next);
  const ids = { wwn: index(old, "wwn"), pair: index(old, "pair") };
  const newIds = { wwn: index(next, "wwn"), pair: index(next, "pair") };
  const ambiguous = (key: Key, id: string | null) =>
    id && (ids[key].get(id) === null || newIds[key].get(id) === null);

  // Controller paths and subsystem numbers are topology, not durable namespace identifiers.
  // Match globally before looking at occupied paths so swaps are two moves.
  for (const key of ["wwn", "pair"] as const) {
    for (const entry of pending) {
      const id = entry[key];
      if (!id || ambiguous(key, id)) continue;
      const before = ids[key].get(id);
      if (!before || !remaining.has(before.path)) continue;
      if (key === "pair" && ((before.wwn && entry.wwn) ||
          ambiguous("wwn", before.wwn) || ambiguous("wwn", entry.wwn))) continue;
      if (before.path !== entry.path) {
        changes.set(entry.disk, { kind: "moved", before: before.disk, inferred: key === "pair" });
      }
      remaining.delete(before.path);
      pending.delete(entry);
    }
  }

  for (const entry of pending) {
    const before = remaining.get(entry.path);
    if (!before) {
      changes.set(entry.disk, { kind: "added" });
      continue;
    }
    remaining.delete(entry.path);
    if (ambiguous("wwn", before.wwn) || ambiguous("wwn", entry.wwn)) continue;
    const key = before.wwn && entry.wwn ? "wwn" : "pair";
    if (before[key] && entry[key] && before[key] !== entry[key] &&
        !ambiguous(key, before[key]) && !ambiguous(key, entry[key])) {
      changes.set(entry.disk, { kind: "replaced", before: before.disk, inferred: key === "pair" });
    }
  }
  for (const { disk } of remaining.values()) changes.set(disk, { kind: "removed" });
  return changes;
}
