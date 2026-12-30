import { useEffect, useRef, useState } from "react";
import { isAbortError } from "../api";
import { useBootstrap } from "../state/catalog";
import { useApi } from "../state/StudioContext";

export function useFolderPicker(initial: string, onPick: (path: string) => void, onError: (error: unknown) => void) {
  const api = useApi();
  const { host } = useBootstrap();
  const request = useRef<AbortController | null>(null);
  const [browsing, setBrowsing] = useState(false);
  useEffect(() => () => request.current?.abort(), []);

  async function browse() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBrowsing(true);
    onError(null);
    try {
      const { path } = await api.pickFolder(initial ? { initial } : {}, controller.signal);
      if (!controller.signal.aborted && path !== null) onPick(path);
    } catch (error) {
      if (!controller.signal.aborted && !isAbortError(error)) onError(error);
    } finally {
      request.current = null;
      setBrowsing(false);
    }
  }

  return { canBrowse: host.os.toLowerCase() === "windows", browsing, browse, cancelBrowse: () => request.current?.abort() };
}
