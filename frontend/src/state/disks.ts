import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, type DiskInventory } from "../api";
import { useStudioEvents } from "./events";
import { scheduleRead } from "./startRead";
import { useApi } from "./StudioContext";

export interface DiskList {
  /** Latest answer (may carry its own `error`); null before it and after a failed request. */
  inventory: DiskInventory | null;
  /** Why the latest request failed (network, HTTP). */
  failure: unknown;
  loading: boolean;
  refreshing: boolean;
}

const EMPTY: DiskList = { inventory: null, failure: null, loading: false, refreshing: false };

// Match services.disks.machine_of, including before a first inventory arrives.
function machineOf(id: string) {
  return id.startsWith("ssh:") || id.startsWith("wsl:") ? id : "local";
}

/** 409 `disks_changed` on the designation PUT. */
export function isDisksChanged(error: unknown): boolean {
  return error instanceof ApiError && error.code === "disks_changed";
}

/**
 * Disk lists (§5.4) of the current environments, loaded from the server's cache and reloaded
 * (from the cache) on `disks_changed` for their machine or a socket reopen. Only `refresh` makes
 * the server query again. A refresh and a cache read triggered by events or a tab switch
 * can overlap in either order. Prefer the higher server version even if its request started first.
 */
export function useDiskLists(environmentIds: readonly string[], { compare = false } = {}) {
  const api = useApi();
  const [lists, setLists] = useState<Record<string, DiskList>>({});
  const key = [...new Set(environmentIds)].sort().join("\n");
  const shown = useMemo(() => new Set(key.split("\n").filter(Boolean)), [key]);
  const scope = useRef<{ ids: Set<string>; signal: AbortSignal } | null>(null);
  // Manual scans keep their environment locked across tab switches. Reconnecting
  // starts a new lifetime because the server may have reset its version numbers.
  const connection = useRef<AbortController | null>(null);
  const pendingScans = useRef(new Map<string, AbortSignal | "failed" | "ssh">());
  useEffect(() => {
    connection.current = new AbortController();
    return () => connection.current?.abort();
  }, []);
  const latest = useRef(new Map<string, number>());
  // HTTP errors hide the inventory but must not erase the last accepted version.
  const serverVersions = useRef(new Map<string, number>());

  const load = useCallback(
    async (environmentId: string, reason: "open" | "reload" | "ssh" | "refresh") => {
      if (!connection.current || !scope.current?.ids.has(environmentId)) return;
      const machine = machineOf(environmentId);
      // The server shields a running scan from client disconnects. Before allowing
      // disk selection again, rejoin it when this environment is visible.
      const pending = pendingScans.current.get(machine);
      if (pending === "failed" && reason === "reload") return;
      const rejoin = pending === "failed" || (pending !== "ssh" && pending?.aborted);
      const refresh = reason === "refresh" || (reason === "open" && !!rejoin);
      // Keep the SSH result read cache-only across interrupted requests.
      const cacheOnly = !refresh && (reason === "ssh" || pending === "ssh");
      const signal = refresh ? connection.current.signal
        : AbortSignal.any([connection.current.signal, scope.current.signal]);
      if (signal.aborted) return;
      if (refresh) {
        if (compare) pendingScans.current.delete(machine);
        else pendingScans.current.set(machine, signal);
      } else if (cacheOnly) pendingScans.current.set(machine, "ssh");
      const requestId = (latest.current.get(machine) ?? 0) + 1;
      const versions = serverVersions.current;
      const version = () => versions.get(machine) ?? -1;
      const startVersion = version();
      latest.current.set(machine, requestId);
      const patch = (change: (previous: DiskList) => Partial<DiskList>) =>
        setLists((all) => {
          const previous = all[machine] ?? EMPTY;
          return { ...all, [machine]: { ...previous, ...change(previous) } };
        });
      const isLatest = () => latest.current.get(machine) === requestId;
      patch((previous) => ({ loading: true, refreshing: refresh || previous.refreshing }));
      try {
        const inventory = await api.getEnvironmentDisks(environmentId, { refresh, compare, signal, cacheOnly });
        if (signal.aborted) return;
        const latestRequest = isLatest();
        // A delayed cache response cannot establish that a lost scan completed.
        // An interactive SSH query publishes its own inventory before it exits.
        const current = pendingScans.current.get(machine);
        if (current === "failed" || (current === "ssh" && !cacheOnly)) return;
        if (inventory.version < version()) {
          if (latestRequest) patch(() => ({ loading: false }));
          return;
        }
        if (!latestRequest && inventory.version === version()) return;
        if (current === "ssh") pendingScans.current.delete(machine);
        versions.set(machine, inventory.version);
        patch((previous) => ({ inventory, failure: null, loading: !latestRequest && previous.loading }));
      } catch (failure) {
        if (signal.aborted) return;
        if (refresh && !compare) {
          pendingScans.current.set(machine, "failed");
          patch(() => ({ inventory: null, failure, loading: false }));
        } else if (version() > startVersion) {
          if (isLatest()) patch(() => ({ loading: false }));
        } else if (isLatest() || refresh) {
          // Cache reads already in flight may only clear this failure with a newer version.
          if (refresh) latest.current.set(machine, latest.current.get(machine)! + 1);
          patch(() => ({ inventory: null, failure, loading: false }));
        }
      } finally {
        if (refresh && !signal.aborted) {
          if (pendingScans.current.get(machine) === signal) pendingScans.current.delete(machine);
          patch(() => ({ refreshing: false }));
        }
      }
    },
    [api, compare],
  );

  useEffect(() => scheduleRead((signal) => {
    scope.current = { ids: shown, signal };
    for (const id of shown) void load(id, "open");
  }), [shown, load]);

  useStudioEvents(["disks_changed"], (event) => {
    if (!event) {
      connection.current?.abort();
      connection.current = new AbortController();
      serverVersions.current.clear();
      latest.current.clear();
      setLists({});
    }
    for (const id of shown) {
      if (!event) void load(id, "open");
      else if (machineOf(id) === event.machine) void load(id, "reload");
    }
  });

  const reload = useCallback((id: string, afterSsh = false) => void load(id, afterSsh ? "ssh" : "reload"), [load]);
  const refresh = useCallback((id: string) => void load(id, "refresh"), [load]);
  return { listFor: (id: string) => lists[machineOf(id)], reload, refresh };
}
