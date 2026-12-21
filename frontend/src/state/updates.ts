import { useState } from "react";
import { useApi } from "./StudioContext";
import { useResource } from "./useResource";

export function useUpdates() {
  const api = useApi();
  const check = useResource("updates", (signal) => api.checkForUpdate(signal));
  const [preparing, setPreparing] = useState(false);
  const [prepareError, setPrepareError] = useState<unknown>(null);
  const [prepared, setPrepared] = useState<{ version: string; executable: string } | null>(null);
  const update = check.error ? null : check.data?.update ?? null;

  async function prepare() {
    if (!update?.can_prepare || preparing) return;
    setPreparing(true);
    setPrepareError(null);
    try {
      const result = await api.prepareUpdate(update.version);
      setPrepared({ version: update.version, executable: result.executable });
    } catch (error) {
      setPrepareError(error);
    } finally {
      setPreparing(false);
    }
  }

  return { check, update, prepared, preparing, prepareError, prepare };
}

export type StudioUpdates = ReturnType<typeof useUpdates>;
