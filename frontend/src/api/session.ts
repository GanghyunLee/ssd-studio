/**
 * Session (cookie) validity. The backend answers a missing/expired session with HTTP 401 or
 * WebSocket close code 4401, and a request from a disallowed Host/Origin with 403 / 4403
 * (architecture.md §4.1). Either one ends the session for good: the app replaces the whole UI with
 * a full-page notice, since the cookie can only be renewed through the address the backend prints
 * at startup (`/_studio/bootstrap/<token>`).
 */
export type SessionEndReason = "expired" | "forbidden";

export interface SessionState {
  isExpired: () => boolean;
  /** Why the session ended; `null` while it is valid. */
  reason: () => SessionEndReason | null;
  expire: (reason?: SessionEndReason) => void;
  subscribe: (listener: () => void) => () => void;
}

export function createSessionState(): SessionState {
  let ended: SessionEndReason | null = null;
  const listeners = new Set<() => void>();
  return {
    isExpired: () => ended !== null,
    reason: () => ended,
    expire: (reason = "expired") => {
      if (ended) return;
      ended = reason;
      for (const listener of listeners) listener();
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
