import { useEffect, useRef, useState } from "react";
import { ApiError, type VmStatus, type VmTarget } from "../../api";
import { useApi } from "../../state/StudioContext";
import { scheduleRead } from "../../state/startRead";

const VM_POLL_INTERVAL_MS = 5_000;

interface StatusResult {
  status: VmStatus | null;
  error: unknown;
}

function verifyTarget(status: VmStatus, targetId: string): VmStatus {
  if (status.environment_id !== targetId) throw new Error("선택한 실행 대상의 상태를 받지 못했습니다.");
  return status;
}

// The dock is keyed by target ID and version. A mutation owns the target until it
// settles, even if its tab closes. Always recheck the host after a mutation.
export function useVmStatus(
  target: VmTarget,
  busy: boolean,
  onBusyChange: (busy: boolean) => void,
  reloadTargets: () => void,
) {
  const api = useApi();
  const targetId = target.id;
  const [result, setResult] = useState<StatusResult | null>(null);
  const [checking, setChecking] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [operation, setOperation] = useState<string | null>(null);
  const [operationError, setOperationError] = useState<{ title: string; error: unknown } | null>(null);
  const inFlight = useRef(false);
  const stopPoll = useRef<(() => void) | null>(null);

  useEffect(() => {
    if (busy || operation !== null) return;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function checkStatus(signal: AbortSignal) {
      try {
        const status = verifyTarget(await api.getVmStatus(target, signal), targetId);
        if (!signal.aborted) setResult({ status, error: null });
      } catch (error) {
        if (!signal.aborted) {
          setResult({ status: null, error });
          if (error instanceof ApiError && error.code === "environment_changed") reloadTargets();
        }
      } finally {
        if (!signal.aborted) {
          setChecking(false);
          timer = setTimeout(() => void checkStatus(signal), VM_POLL_INTERVAL_MS);
        }
      }
    }

    const cancel = scheduleRead(checkStatus);
    stopPoll.current = () => {
      cancel();
      clearTimeout(timer);
    };
    return () => {
      stopPoll.current?.();
      stopPoll.current = null;
    };
  }, [api, target, targetId, refresh, busy, operation, reloadTargets]);

  function refreshStatus() {
    stopPoll.current?.();
    setChecking(true);
    setRefresh((count) => count + 1);
  }

  async function perform(
    key: string,
    title: string | null,
    request: () => Promise<VmStatus | void>,
    scope: "host" | "instance" = "host",
  ): Promise<void> {
    if (inFlight.current) return;
    inFlight.current = true;
    onBusyChange(true);
    stopPoll.current?.();
    setOperation(key);
    setOperationError(null);
    try {
      const updated = await request();
      if (updated) {
        const verified = verifyTarget(updated, targetId);
        // The host skips shared changes if any instance cannot be verified.
        if (verified.state === "unknown" && (scope === "host" || !verified.instances?.length)) {
          throw new Error(verified.message);
        }
        setResult({ status: verified, error: null });
      }
    } catch (error) {
      // A lost response may follow a successful action. Check the target again before retrying.
      setResult(null);
      if (error instanceof ApiError && error.code === "environment_changed") reloadTargets();
      if (title === null) throw error;
      setOperationError({ title, error });
    } finally {
      inFlight.current = false;
      onBusyChange(false);
      setChecking(true);
      setOperation(null);
      setRefresh((count) => count + 1);
    }
  }

  return { result, checking, operation, operationError, refreshStatus, perform };
}
