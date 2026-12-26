import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, type DiskInventory } from "../api";
import { useStudioEvents } from "./events";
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

/** 409 `disks_changed` on the designation PUT. */
export function isDisksChanged(error: unknown): boolean {
  return error instanceof ApiError && error.code === "disks_changed";
}

/**
 * Disk lists (§5.4) of the current environments, loaded from the server's cache and reloaded
 * (from the cache) on `disks_changed` for their machine or a socket reopen. Only `refresh` makes
 * the server query again. For dashboard comparisons, a refresh and its event-driven cache read
 * can overlap in either order. Prefer the higher server version even if its request started first.
 */
export function useDiskLists(environmentIds: readonly string[], { compare = false } = {}) {
  const api = useApi();
  const [lists, setLists] = useState<Record<string, DiskList>>({});
  const listsRef = useRef(lists);
  const latest = useRef(new Map<string, number>());
  // HTTP errors hide the inventory but must not erase the last accepted dashboard version.
  const comparisonVersions = useRef(new Map<string, number>());
  useEffect(() => {
    listsRef.current = lists;
  });

  const load = useCallback(
    async (environmentId: string, refresh = false) => {
      const requestId = (latest.current.get(environmentId) ?? 0) + 1;
      const versions = comparisonVersions.current;
      const version = () => versions.get(environmentId) ?? -1;
      const startVersion = version();
      latest.current.set(environmentId, requestId);
      const patch = (change: (previous: DiskList) => Partial<DiskList>) =>
        setLists((all) => {
          const previous = all[environmentId] ?? EMPTY;
          return { ...all, [environmentId]: { ...previous, ...change(previous) } };
        });
      const isLatest = () => latest.current.get(environmentId) === requestId;
      patch((previous) => ({ loading: true, refreshing: refresh || previous.refreshing }));
      try {
        const inventory = await api.getEnvironmentDisks(environmentId, { refresh, compare });
        if (versions !== comparisonVersions.current) return;
        const latestRequest = isLatest();
        if (compare && inventory.version < version()) {
          if (latestRequest) patch(() => ({ loading: false }));
          return;
        }
        if (!latestRequest && (!compare || inventory.version <= version())) return;
        if (compare) versions.set(environmentId, inventory.version);
        patch((previous) => ({ inventory, failure: null, loading: !latestRequest && previous.loading }));
      } catch (failure) {
        if (versions !== comparisonVersions.current) return;
        if (compare && version() > startVersion) {
          if (isLatest()) patch(() => ({ loading: false }));
        } else if (isLatest() || (compare && refresh)) {
          // Cache reads already in flight may only clear this failure with a newer version.
          if (compare && refresh) latest.current.set(environmentId, latest.current.get(environmentId)! + 1);
          patch(() => ({ inventory: null, failure, loading: false }));
        }
      } finally {
        if (refresh && versions === comparisonVersions.current) patch(() => ({ refreshing: false }));
      }
    },
    [api, compare],
  );

  const key = [...new Set(environmentIds)].sort().join("\n");
  useEffect(() => {
    for (const environmentId of key.split("\n")) {
      if (environmentId) void load(environmentId);
    }
  }, [key, load]);

  useStudioEvents(["disks_changed"], (event) => {
    const shown = new Set(key.split("\n"));
    if (compare) {
      // A reconnect may reach a restarted server. Its cache is authoritative and older
      // in-flight responses belong to the previous connection.
      if (!event) {
        comparisonVersions.current = new Map();
        setLists({});
      }
      for (const id of shown) {
        const machine = id.startsWith("ssh:") ? id : "local";
        if (id && (!event || machine === event.machine)) void load(id);
      }
      return;
    }
    if (event?.invalidated === true && typeof event.machine === "string" && shown.has(event.machine)) {
      void load(event.machine);
      return;
    }
    for (const [environmentId, list] of Object.entries(listsRef.current)) {
      if (!shown.has(environmentId)) continue;
      // `null`: the socket (re)opened and an announcement may have been missed.
      if (!event || (list.inventory && list.inventory.machine === event.machine)) void load(environmentId);
    }
  });

  return useMemo(
    () => ({
      lists,
      reload: (environmentId: string) => void load(environmentId),
      refresh: (environmentId: string) => void load(environmentId, true),
    }),
    [lists, load],
  );
}
