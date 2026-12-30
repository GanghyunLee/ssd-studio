import type { Workspace } from "../api";

export interface WorkspaceSnapshot {
  published: number;
  // Keep provisional roots for out-of-order probes, but never publish them to the UI.
  snapshot?: Workspace[];
  data?: Workspace[];
}

export function sameCheckout(a: Workspace, b: Workspace) {
  return a.id === b.id && a.checkout_root_id === b.checkout_root_id && a.kind === b.kind && a.branch === b.branch &&
    (a.branch !== null || a.head === b.head);
}

// Independent checks cover different destinations. Only a newer list can replace the tree,
// but an older check can still supply availability for a checkout that hasn't changed.
export function mergeCheck(reads: WorkspaceSnapshot, sequence: number, data: Workspace[], id?: string) {
  const stale = sequence < reads.published;
  const base = stale ? reads.snapshot ?? reads.data ?? [] : data;
  const other = stale ? data : reads.data;
  if (!other) return base;
  // An unconfirmed root may temporarily share an id with another checkout.
  const roots = new Map<string, Workspace>();
  const byId = new Map<string, Workspace[]>();
  for (const item of other) {
    if (item.checkout_root_id && !roots.has(item.checkout_root_id)) roots.set(item.checkout_root_id, item);
    if (id === undefined) continue;
    const matches = byId.get(item.id);
    if (matches) matches.push(item);
    else byId.set(item.id, [item]);
  }
  return base.map((entry) => {
    // Compare probe order per root. A cached path retains its original revision.
    if (entry.checkout_root_id) {
      const newer = roots.get(entry.checkout_root_id);
      if (newer && (newer.path_revision ?? 0) > (entry.path_revision ?? 0)) {
        const mapped = { ...entry, id: newer.id, path: newer.path, path_revision: newer.path_revision };
        if (mapped.id !== entry.id) {
          mapped.checkout_available = sameCheckout(mapped, newer) && !newer.prunable ? newer.checkout_available : null;
        }
        entry = mapped;
      }
    }
    if (id === undefined || entry.prunable || (stale ? entry.id !== id : entry.id === id)) return entry;
    const verified = byId.get(entry.id)?.find((item) => sameCheckout(entry, item));
    if (verified?.checkout_available == null || verified.prunable) return entry;
    return { ...entry, checkout_available: verified.checkout_available };
  });
}

// Discovery permits an unknown availability. Binding a conversation requires positive checks.
export function confirmedCheckout(observed: Workspace[], current: Workspace[], id: string, requireAvailable: boolean) {
  const before = observed.find(entry => entry.id === id);
  const after = current.find(entry => entry.id === id);
  return !!before && !!after && !before.prunable && !after.prunable && sameCheckout(before, after) &&
    (requireAvailable
      ? before.checkout_available === true && after.checkout_available === true
      : before.checkout_available !== false && after.checkout_available !== false);
}
