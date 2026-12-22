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
 * the server query again. The latest request per environment wins.
 */
export function useDiskLists(environmentIds: readonly string[]) {
  const api = useApi();
  const [lists, setLists] = useState<Record<string, DiskList>>({});
  const listsRef = useRef(lists);
  const latest = useRef(new Map<string, number>());
  useEffect(() => {
    listsRef.current = lists;
  });

  const load = useCallback(
    async (environmentId: string, refresh = false) => {
      const requestId = (latest.current.get(environmentId) ?? 0) + 1;
      latest.current.set(environmentId, requestId);
      const patch = (change: (previous: DiskList) => Partial<DiskList>) =>
        setLists((all) => {
          const previous = all[environmentId] ?? EMPTY;
          return { ...all, [environmentId]: { ...previous, ...change(previous) } };
        });
      const isLatest = () => latest.current.get(environmentId) === requestId;
      patch((previous) => ({ loading: true, refreshing: refresh || previous.refreshing }));
      try {
        const inventory = await api.getEnvironmentDisks(environmentId, { refresh });
        if (isLatest()) patch(() => ({ inventory, failure: null, loading: false }));
      } catch (failure) {
        if (isLatest()) patch(() => ({ inventory: null, failure, loading: false }));
      } finally {
        if (refresh) patch(() => ({ refreshing: false }));
      }
    },
    [api],
  );

  const key = [...new Set(environmentIds)].sort().join("\n");
  useEffect(() => {
    for (const environmentId of key.split("\n")) {
      if (environmentId) void load(environmentId);
    }
  }, [key, load]);

  useStudioEvents(["disks_changed"], (event) => {
    const shown = new Set(key.split("\n"));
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
