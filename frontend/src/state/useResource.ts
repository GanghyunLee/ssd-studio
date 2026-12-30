import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { isAbortError } from "../api";
import { startRead } from "./startRead";

export type ResourceStatus = "loading" | "ready" | "error";

export interface Resource<T> {
  status: ResourceStatus;
  /** Last successfully loaded value unless the key changes or a clear reload starts. */
  data: T | undefined;
  error: unknown;
  reload: () => void;
}

/**
 * Loads `load()` when `key` changes and on `reload()`. Only the latest request can update the
 * state; earlier ones are aborted. A `null` key loads nothing.
 */
export function useResource<T>(
  key: string | null,
  load: (signal: AbortSignal) => Promise<T>,
  { reloadMode = "background" }: { reloadMode?: "background" | "loading" | "clear" } = {},
): Resource<T> {
  const [state, setState] = useState<{
    generation: number;
    key: string | null;
    status: ResourceStatus;
    data: T | undefined;
    error: unknown;
  }>({ generation: 0, key, status: "loading", data: undefined, error: null });
  const [generation, setGeneration] = useState(0);
  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  }, [load]);

  // A new key or explicit clear must not expose stale data, even if the next read fails.
  const reloading = state.generation !== generation;
  if (state.key !== key || (reloadMode === "clear" && reloading)) {
    setState({ generation, key, status: "loading", data: undefined, error: null });
  }

  useEffect(() => {
    if (key === null) return undefined;
    return startRead(
      // Capture this key's loader before the microtask, even if a new render commits first.
      loadRef.current,
      (data) => setState({ generation, key, status: "ready", data, error: null }),
      (error) => {
        if (isAbortError(error)) return;
        setState((previous) =>
          previous.key === key
            ? { generation, key, status: previous.data === undefined ? "error" : "ready", data: previous.data, error }
            : previous,
        );
      },
    );
  }, [key, generation]);

  const reload = useCallback(() => setGeneration((value) => value + 1), []);

  const { data, error } = state;
  // Editors can wait for a fresh snapshot while read-only views keep displaying the last one.
  const status = reloadMode === "loading" && reloading ? "loading" : state.status;
  return useMemo(() => ({ status, data, error, reload }), [status, data, error, reload]);
}
