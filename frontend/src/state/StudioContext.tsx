import { createContext, useContext, type ReactNode } from "react";
import { sessionState, studioApi, type SessionState, type StudioApi } from "../api";
import type { WebSocketFactory } from "../api/socket";

/** External dependencies of the UI, injectable for tests. */
export interface StudioDeps {
  api: StudioApi;
  session: SessionState;
  /** WebSocket constructor override (tests); `undefined` = the browser's `WebSocket`. */
  createSocket?: WebSocketFactory;
  /** `fetch` used by the agent chat client (so a 401 there also expires the session). */
  fetch?: typeof fetch;
}

const defaultDeps: StudioDeps = { api: studioApi, session: sessionState };

const StudioDepsContext = createContext<StudioDeps>(defaultDeps);

export function StudioDepsProvider({ deps, children }: { deps: StudioDeps; children: ReactNode }) {
  return <StudioDepsContext.Provider value={deps}>{children}</StudioDepsContext.Provider>;
}

export function useStudioDeps(): StudioDeps {
  return useContext(StudioDepsContext);
}

export function useApi(): StudioApi {
  return useContext(StudioDepsContext).api;
}

/** At most one session check per this interval, however many sockets keep failing. */
export const SESSION_CHECK_INTERVAL_MS = 5_000;

const sessionChecks = new WeakMap<StudioApi, () => void>();

/**
 * Asks the server whether the browser session is still valid (`GET /bootstrap`). A socket the
 * server refuses for an expired cookie or a disallowed Origin reaches the browser as a plain
 * 1006, so sockets that keep failing their handshake call this; a 401/403 answer ends the session
 * through the HTTP client (`onUnauthorized`). Shared per API and throttled: a dozen terminals
 * retrying together cost one request.
 */
export function sessionCheckFor(api: StudioApi): () => void {
  let check = sessionChecks.get(api);
  if (!check) {
    let pending = false;
    let last = Number.NEGATIVE_INFINITY;
    check = () => {
      const now = Date.now();
      if (pending || now - last < SESSION_CHECK_INTERVAL_MS) return;
      pending = true;
      last = now;
      // Any other failure (server down) is what the sockets are already retrying.
      void api
        .bootstrap()
        .catch(() => undefined)
        .finally(() => {
          pending = false;
        });
    };
    sessionChecks.set(api, check);
  }
  return check;
}
