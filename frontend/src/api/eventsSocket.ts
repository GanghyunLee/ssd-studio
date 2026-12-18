import type { SessionEndReason } from "./session";
import {
  ReconnectingSocket,
  SESSION_CHECK_AFTER_FAILURES,
  sessionEndFromClose,
  websocketUrl,
  type BackoffOptions,
  type SocketStatus,
  type WebSocketFactory,
} from "./socket";
import { STUDIO_API_BASE } from "./studio";
import { STUDIO_EVENT_TYPES, type StudioEvent, type StudioEventType } from "./types";

export const EVENTS_SOCKET_PATH = `${STUDIO_API_BASE}/events`;

export function parseStudioEvent(text: string): StudioEvent | null {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof value !== "object" || value === null) return null;
  const type = (value as { type?: unknown }).type;
  if (!STUDIO_EVENT_TYPES.includes(type as StudioEventType)) return null;
  return value as StudioEvent;
}

export interface StudioEventsHandlers {
  onEvent: (event: StudioEvent) => void;
  /**
   * The socket opened. Changes before this point were not announced (lists fetched before the
   * first open, or anything during a drop), so the lists loaded so far must be refetched.
   * `reconnect` is false for the first open.
   */
  onResync: (info: { reconnect: boolean }) => void;
  onConnectionChange: (connected: boolean, status: SocketStatus) => void;
  /** The server closed the socket with 4401/4403: the browser session is over. */
  onSessionEnd: (reason: SessionEndReason) => void;
}

export interface StudioEventsOptions {
  createSocket?: WebSocketFactory;
  backoff?: BackoffOptions;
  url?: string;
  /** Checks the browser session over REST after repeated failed handshakes (see `socket.ts`). */
  checkSession?: () => void;
}

/**
 * The single `/api/studio/events` socket (architecture.md §4.3). Reconnects after any drop (the
 * server uses 1013 for a slow client and 1001 on shutdown) except a rejected session.
 */
export class StudioEventsSocket {
  private readonly socket: ReconnectingSocket;

  constructor(handlers: StudioEventsHandlers, options: StudioEventsOptions = {}) {
    this.socket = new ReconnectingSocket({
      url: options.url ?? websocketUrl(EVENTS_SOCKET_PATH),
      createSocket: options.createSocket,
      backoff: options.backoff,
      shouldReconnect: (code) => {
        const sessionEnd = sessionEndFromClose(code);
        if (!sessionEnd) return true;
        handlers.onSessionEnd(sessionEnd);
        return false;
      },
      onHandshakeFailure: (failures) => {
        if (failures >= SESSION_CHECK_AFTER_FAILURES) options.checkSession?.();
      },
      onOpen: (info) => handlers.onResync(info),
      onMessage: (text) => {
        const event = parseStudioEvent(text);
        if (event) handlers.onEvent(event);
      },
      onStatus: (status) => handlers.onConnectionChange(status === "open", status),
    });
  }

  start(): void {
    this.socket.start();
  }

  retryNow(): void {
    this.socket.retryNow();
  }

  stop(): void {
    this.socket.stop();
  }
}
