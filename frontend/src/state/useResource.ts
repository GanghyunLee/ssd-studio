import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { isAbortError } from "../api";

export type ResourceStatus = "loading" | "ready" | "error";

export interface Resource<T> {
  status: ResourceStatus;
  /** Last successfully loaded value; kept while reloading and after a failed reload. */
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
): Resource<T> {
  const [state, setState] = useState<{
    key: string | null;
    status: ResourceStatus;
    data: T | undefined;
    error: unknown;
  }>({ key, status: "loading", data: undefined, error: null });
  const [generation, setGeneration] = useState(0);
  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  });

  // A new key starts from scratch (no stale data from another key).
  if (state.key !== key) {
    setState({ key, status: "loading", data: undefined, error: null });
  }

  useEffect(() => {
    if (key === null) return undefined;
    const controller = new AbortController();
    loadRef
      .current(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setState({ key, status: "ready", data, error: null });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted || isAbortError(error)) return;
        setState((previous) =>
          previous.key === key
            ? { key, status: previous.data === undefined ? "error" : "ready", data: previous.data, error }
            : previous,
        );
      });
    return () => controller.abort();
  }, [key, generation]);

  const reload = useCallback(() => setGeneration((value) => value + 1), []);

  const { status, data, error } = state;
  return useMemo(() => ({ status, data, error, reload }), [status, data, error, reload]);
}
