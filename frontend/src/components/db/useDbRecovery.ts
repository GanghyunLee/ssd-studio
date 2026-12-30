import { useCallback, useEffect, useRef, useState } from "react";
import type { DbSource, DbTabSnapshot } from "../../api/studio";
import { useStudioDeps } from "../../state/StudioContext";

interface Entry {
  source: DbSource;
  snapshot: DbTabSnapshot;
  enabled: boolean;
  generation: number | null;
  status: "pending" | "saved" | "failed" | "memory" | "conflict";
  timer?: number;
  writing?: boolean;
  version: number;
}

function sameTabs(a: DbTabSnapshot, b: DbTabSnapshot) {
  return a.selected === b.selected && a.sql.length === b.sql.length &&
    a.sql.every((sql, i) => sql === b.sql[i]);
}

// Keep the local editor and require explicit approval for a different server snapshot.
function reconcile(entry: Entry) {
  const source = entry.source;
  window.clearTimeout(entry.timer);
  entry.generation = source.tab_generation ?? null;
  entry.enabled = !!source.tabs;
  entry.status = !source.tabs ? "memory" : sameTabs(entry.snapshot, source.tabs) ? "saved" : "conflict";
}

export function useDbRecovery(sources: DbSource[]) {
  const { api } = useStudioDeps();
  const cache = useRef(new Map<string, Entry>());
  const [, refresh] = useState(0);

  useEffect(() => {
    let changed = false;
    const byId = new Map(sources.map(source => [source.id, source]));
    for (const [id, entry] of cache.current) {
      const source = byId.get(id);
      if (!source) {
        window.clearTimeout(entry.timer);
        cache.current.delete(id);
        continue;
      }
      if (source === entry.source) continue;
      const generation = source.tab_generation ?? null;
      if ((generation ?? 0) < Math.max(entry.generation ?? 0, entry.source.tab_generation ?? 0)) continue;
      entry.source = source;
      if (entry.writing || (entry.generation === generation && entry.status !== "failed")) continue;
      reconcile(entry);
      changed = true;
    }
    if (changed) refresh((n) => n + 1);
  }, [sources]);

  // Serialize saves per source. Edits during a write coalesce into the latest snapshot.
  const flush = useCallback(async (id: string) => {
    const entry = cache.current.get(id);
    if (!entry || entry.writing || entry.status !== "pending") return;
    entry.writing = true;
    while (cache.current.get(id) === entry) {
      const version = entry.version;
      const source = entry.source;
      const generation = entry.generation;
      try {
        const response = await api.saveDbTabs(id, entry.enabled ? entry.snapshot : null, generation);
        entry.generation = response.generation;
        entry.status = entry.enabled ? "saved" : "memory";
      } catch {
        entry.status = "failed";
      }
      // A list refresh during the PUT may already include a concurrent save.
      const refreshed = entry.source.tab_generation ?? null;
      if (entry.source !== source && (refreshed ?? 0) > (entry.generation ?? 0)) {
        reconcile(entry);
        break;
      }
      if (version === entry.version) break;
      entry.status = "pending";
    }
    entry.writing = false;
    refresh((n) => n + 1);
  }, [api]);

  useEffect(() => {
    const save = () => cache.current.forEach((_, id) => void flush(id));
    window.addEventListener("pagehide", save);
    return () => {
      window.removeEventListener("pagehide", save);
      save();
    };
  }, [flush]);

  const remember = useCallback((source: DbSource, snapshot: DbTabSnapshot, toggle?: boolean) => {
    const entry = cache.current.get(source.id);
    const enabled = toggle ?? entry?.enabled ?? !!source.tabs;
    const current: Entry = entry ?? {
      source, snapshot, enabled, generation: source.tab_generation ?? null, version: 0, status: "memory",
    };
    cache.current.set(source.id, current);
    if (toggle === undefined && sameTabs(current.snapshot, snapshot)) return;
    current.snapshot = snapshot;
    current.enabled = enabled;
    if (toggle === undefined && (!enabled || current.status === "conflict" || current.status === "failed")) return;
    const alreadyPending = current.status === "pending";
    current.version++;
    current.status = "pending";
    window.clearTimeout(current.timer);
    if (toggle === undefined) current.timer = window.setTimeout(() => void flush(source.id), 500);
    else void flush(source.id);
    if (!alreadyPending || toggle !== undefined) refresh((n) => n + 1);
  }, [flush]);

  return { get: (id: string) => cache.current.get(id), remember, flush };
}
