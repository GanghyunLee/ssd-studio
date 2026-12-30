import { useCallback } from "react";
import { ApiError, type Workspace } from "../../api";
import { API_ERROR_CODES } from "../../api/http";
import { sameCheckout } from "../../state/workspaceSnapshot";
import { useProjects, type CheckoutWatch } from "../../state/projects";
import { useApi } from "../../state/StudioContext";

export function missingDirectory(workspace: Workspace) {
  return workspace.prunable || workspace.checkout_available === false;
}

export function matchesCheckout(target: Workspace, list: Workspace[] | undefined, verified = false) {
  const destination = list?.find((entry) => entry.id === target.id);
  return destination?.kind === "worktree" && !missingDirectory(destination) &&
    (!verified || destination.checkout_available === true) &&
    (target.branch !== null || !!target.head) && sameCheckout(target, destination);
}

// Stalled reads restart at minute 1 and minute 3. Never submit the copy twice.
const CHECKOUT_TIMEOUTS = [60_000, 120_000, 180_000];

function verifyContinuation(target: Workspace, reload: ReturnType<typeof useProjects>["reloadWorkspaces"]) {
  const controller = new AbortController();
  return verifyWithRetries(target, reload, controller).finally(() => controller.abort());
}

async function verifyWithRetries(
  target: Workspace, reload: ReturnType<typeof useProjects>["reloadWorkspaces"], lifetime: AbortController,
) {
  const watch: CheckoutWatch = { target, controller: lifetime };
  for (const [index, timeout] of CHECKOUT_TIMEOUTS.entries()) {
    lifetime.signal.throwIfAborted();
    const controller = new AbortController();
    let timer: number | undefined;
    // A manual refresh may supersede this read, but the caller's deadline still applies.
    const deadline = new Promise<never>((_, reject) => {
      timer = window.setTimeout(() => {
        const error = new ApiError("timeout", "워크트리 확인 시간이 초과되었습니다.", 408);
        reject(error);
        controller.abort(error);
      }, timeout);
    });
    try {
      const entries = await Promise.race([
        reload(target.project_id, { id: target.id, watch, signal: controller.signal }), deadline,
      ]);
      if (!matchesCheckout(target, entries, true)) throw new Error("대상 워크트리가 바뀌었습니다.");
      return;
    } catch (error) {
      // A dropped response body can reject with a native TypeError after headers arrive.
      const retryable = error instanceof TypeError || (error instanceof ApiError &&
        (error.code === API_ERROR_CODES.invalidResponse || error.status === 0 || error.status === 408 || error.status >= 500));
      if (!retryable || index === CHECKOUT_TIMEOUTS.length - 1) throw error;
    } finally {
      window.clearTimeout(timer);
    }
    if (!controller.signal.aborted && !lifetime.signal.aborted) await new Promise<void>((resolve) => {
      const done = () => {
        delete watch.retryNow;
        window.clearTimeout(timer);
        lifetime.signal.removeEventListener("abort", done);
        resolve();
      };
      const timer = window.setTimeout(done, 250);
      watch.retryNow = done;
      lifetime.signal.addEventListener("abort", done, { once: true });
    });
  }
}

export function useWorktreeContinuation(dev: boolean) {
  const api = useApi();
  const { reloadWorkspaces } = useProjects();
  return useCallback(async (target: Workspace, source: Workspace, providerId: string, session: string, run: string) => {
    const result = await api.continueInWorktree({
      dev, project_id: source.project_id, workspace_id: source.id, target_id: target.id,
      session_id: session, provider_id: providerId, run_id: run, branch: target.branch,
    }).catch((error: unknown) => {
      // A conflicting copy ends before verification can refresh the target branch.
      if (error instanceof ApiError && error.status === 409) {
        void reloadWorkspaces(target.project_id, "background").catch(() => {});
      }
      throw error;
    });
    await verifyContinuation(target, reloadWorkspaces);
    return result;
  }, [api, dev, reloadWorkspaces]);
}
