import { useRef, useState } from "react";
import { ApiError } from "../api";
import { useApi } from "./StudioContext";
import { useResource } from "./useResource";

export function useUpdates() {
  const api = useApi();
  const check = useResource("updates", (signal) => api.checkForUpdate(signal));
  const local = useResource("local-update", (signal) => api.localUpdate(signal));
  const [preparing, setPreparing] = useState(false);
  const [prepareError, setPrepareError] = useState<unknown>(null);
  const [justPrepared, setPrepared] = useState<{ version: string; executable: string } | null>(null);
  const [applying, setApplying] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [applyError, setApplyError] = useState<unknown>(null);
  const [confirmVersion, setConfirmVersion] = useState<string | null>(null);
  const applyPending = useRef(false);
  const prepared = justPrepared ?? local.data?.prepared ?? null;
  const update = check.error ? null : check.data?.update ?? null;

  async function prepare() {
    if (!update?.can_prepare || preparing) return;
    setPreparing(true);
    setPrepareError(null);
    try {
      const result = await api.prepareUpdate(update.version);
      setPrepared({ version: update.version, executable: result.executable });
      local.reload();
    } catch (error) {
      setPrepareError(error);
    } finally {
      setPreparing(false);
    }
  }

  async function apply(version: string, confirmStop = false) {
    if (applyPending.current || restarting) return;
    applyPending.current = true;
    setApplying(true);
    setApplyError(null);
    try {
      await api.applyUpdate(version, confirmStop);
      setRestarting(true);
    } catch (error) {
      if (confirmStop) throw error;
      if (error instanceof ApiError && error.code === "update_work_active") {
        setConfirmVersion(version);
      } else {
        setApplyError(error);
      }
    } finally {
      applyPending.current = false;
      setApplying(false);
    }
  }

  return {
    check, update, prepared, preparing, prepareError, prepare, applying, restarting, applyError, apply,
    canRestart: local.data?.can_restart, failure: local.data?.failure, reloadLocal: local.reload, confirmVersion,
    closeConfirmation: () => setConfirmVersion(null),
  };
}

export type StudioUpdates = ReturnType<typeof useUpdates>;
