/** WebSocket helpers shared by the terminal and event sockets: URL building and reconnect. */

import type { SessionEndReason } from "./session";

/** Close codes the backend uses (architecture.md §4.1, `api/auth.py`, `api/terminals.py`). */
export const WS_CLOSE = {
  /** The terminal was closed (or its session ended). Nothing to reconnect to. */
  normal: 1000,
  /** The client fell behind; reconnecting replays from the scrollback. */
  overloaded: 1013,
  /** No session cookie / expired session. */
  unauthenticated: 4401,
  /** Host or Origin not allowed. */
  forbidden: 4403,
  /** No such terminal. */
  notFound: 4404,
} as const;

/** The session problem a close code reports, if any. */
export function sessionEndFromClose(code: number | null): SessionEndReason | null {
  if (code === WS_CLOSE.unauthenticated) return "expired";
  if (code === WS_CLOSE.forbidden) return "forbidden";
  return null;
}

/**
 * Failed handshakes in a row after which a socket asks for a session check. The server rejects
 * a bad session before accepting the socket, and a browser reports such a refusal as a bare 1006,
 * never 4401/4403; only a REST request (`GET /bootstrap`) gets the real 401/403.
 */
export const SESSION_CHECK_AFTER_FAILURES = 2;

/** `ws(s)://<current host><path>`: sockets are same-origin, like the REST API. */
export function websocketUrl(path: string, location: Pick<Location, "protocol" | "host"> = window.location): string {
  const scheme = location.protocol === "https:" ? "wss:" : "ws:";
  return `${scheme}//${location.host}${path}`;
}

export interface BackoffOptions {
  initialMs: number;
  maxMs: number;
  factor: number;
  /** ± fraction of random spread, so many sockets do not retry in lockstep. */
  jitter: number;
}

export const DEFAULT_BACKOFF: BackoffOptions = { initialMs: 500, maxMs: 10_000, factor: 2, jitter: 0.2 };

/** Delay before retry number `attempt` (0-based). */
export function backoffDelay(
  attempt: number,
  options: BackoffOptions = DEFAULT_BACKOFF,
  random: () => number = Math.random,
): number {
  const base = Math.min(options.maxMs, options.initialMs * options.factor ** attempt);
  const spread = base * options.jitter * (random() * 2 - 1);
  return Math.max(0, Math.round(base + spread));
}

// WebSocket.readyState values (spelled out so test doubles need no global WebSocket).
const CONNECTING = 0;
const OPEN = 1;

export type SocketStatus = "connecting" | "open" | "waiting" | "stopped";

export type WebSocketFactory = (url: string) => WebSocket;

export interface StudioSocketOptions {
  url?: string;
  createSocket?: WebSocketFactory;
  backoff?: BackoffOptions;
  checkSession?: () => void;
}

export interface ReconnectingSocketOptions extends StudioSocketOptions {
  url: string;
  onSessionEnd: (reason: SessionEndReason) => void;
  /**
   * Session rejection (4401/4403) goes directly to onSessionEnd. For other closes
   * or creation failures (null), return false to stop reconnecting.
   */
  shouldReconnect?: (closeCode: number | null) => boolean;
  onOpen?: (info: { reconnect: boolean }) => void;
  onMessage?: (data: string) => void;
  onStatus?: (status: SocketStatus, info: { attempt: number }) => void;
}

/**
 * Reconnects until stopped, the session ends, or shouldReconnect returns false.
 * A successful open resets the exponential backoff.
 */
export class ReconnectingSocket {
  private socket: WebSocket | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;
  private failedHandshakes = 0;
  private hasOpened = false;
  private stopped = false;
  private _status: SocketStatus = "stopped";
  private readonly options: ReconnectingSocketOptions;

  constructor(options: ReconnectingSocketOptions) {
    this.options = options;
  }

  get status(): SocketStatus {
    return this._status;
  }

  start(): void {
    this.stopped = false;
    if (this.socket || this.timer) return;
    this.connect();
  }

  /** Sends a text frame; returns false when not connected. */
  send(text: string): boolean {
    if (this.socket?.readyState !== OPEN) return false;
    this.socket.send(text);
    return true;
  }

  /** Retries now instead of waiting for the backoff timer. */
  retryNow(): void {
    if (this.stopped || this._status !== "waiting") return;
    this.clearTimer();
    this.connect();
  }

  stop(): void {
    this.stopped = true;
    this.clearTimer();
    const socket = this.socket;
    this.socket = null;
    if (socket) {
      detach(socket);
      if (socket.readyState === OPEN) {
        socket.close();
      } else if (socket.readyState === CONNECTING) {
        // Closing mid-handshake logs a browser warning (React StrictMode does this on every
        // mount in development); close as soon as it opens instead. A failed handshake needs nothing.
        socket.onopen = () => socket.close();
      }
    }
    this.setStatus("stopped");
  }

  private connect(): void {
    this.setStatus("connecting");
    const create = this.options.createSocket ?? ((url: string) => new WebSocket(url));
    let socket: WebSocket;
    try {
      socket = create(this.options.url);
    } catch {
      this.scheduleReconnect(null);
      return;
    }
    this.socket = socket;
    let opened = false;
    socket.onopen = () => {
      const reconnect = this.hasOpened;
      opened = true;
      this.hasOpened = true;
      this.attempt = 0;
      this.failedHandshakes = 0;
      this.setStatus("open");
      this.options.onOpen?.({ reconnect });
    };
    socket.onmessage = (event: MessageEvent) => {
      if (typeof event.data === "string") this.options.onMessage?.(event.data);
    };
    socket.onclose = (event: CloseEvent) => {
      detach(socket);
      if (this.socket !== socket) return;
      this.socket = null;
      if (!opened && ++this.failedHandshakes >= SESSION_CHECK_AFTER_FAILURES) {
        this.options.checkSession?.();
      }
      this.scheduleReconnect(event.code);
    };
    // `error` is always followed by `close`; reconnecting happens there.
  }

  private scheduleReconnect(closeCode: number | null): void {
    if (this.stopped) return;
    const reason = sessionEndFromClose(closeCode);
    if (reason || this.options.shouldReconnect?.(closeCode) === false) {
      if (reason) this.options.onSessionEnd(reason);
      this.stopped = true;
      this.setStatus("stopped");
      return;
    }
    const delay = backoffDelay(this.attempt, this.options.backoff);
    this.attempt += 1;
    this.setStatus("waiting");
    this.timer = setTimeout(() => {
      this.timer = null;
      this.connect();
    }, delay);
  }

  private clearTimer(): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }

  private setStatus(status: SocketStatus): void {
    this._status = status;
    this.options.onStatus?.(status, { attempt: this.attempt });
  }
}

function detach(socket: WebSocket): void {
  socket.onopen = null;
  socket.onmessage = null;
  socket.onclose = null;
  socket.onerror = null;
}
