import type { SessionEndReason } from "./session";
import {
  ReconnectingSocket,
  SESSION_CHECK_AFTER_FAILURES,
  sessionEndFromClose,
  websocketUrl,
  WS_CLOSE,
  type BackoffOptions,
  type SocketStatus,
  type WebSocketFactory,
} from "./socket";
import { STUDIO_API_BASE } from "./studio";
import type { Terminal, TerminalClientMessage, TerminalServerMessage } from "./types";

export function terminalSocketPath(terminalId: string): string {
  return `${STUDIO_API_BASE}/terminals/${encodeURIComponent(terminalId)}/ws`;
}

/**
 * Largest `data` sent in one input frame. The server closes the socket (1009) on a frame over
 * 262,144 characters, and JSON escaping can grow control characters sixfold (`\u001b`), so a
 * chunk this size stays under the limit whatever it holds.
 */
export const MAX_INPUT_CHUNK = 32_768;

/**
 * Splits input into chunks of at most `size` UTF-16 units, never between the two halves of a
 * surrogate pair (an emoji split across frames would reach the shell as two broken characters).
 */
export function splitInput(data: string, size = MAX_INPUT_CHUNK): string[] {
  if (data.length <= size) return [data];
  const chunks: string[] = [];
  let start = 0;
  while (start < data.length) {
    let end = Math.min(start + size, data.length);
    if (end < data.length && end - start > 1 && isHighSurrogate(data.charCodeAt(end - 1))) end -= 1;
    chunks.push(data.slice(start, end));
    start = end;
  }
  return chunks;
}

function isHighSurrogate(code: number): boolean {
  return code >= 0xd800 && code <= 0xdbff;
}

/** Parses one server frame; `null` for malformed or unknown messages (ignored). */
export function parseTerminalMessage(text: string): TerminalServerMessage | null {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof value !== "object" || value === null) return null;
  const message = value as Record<string, unknown>;
  switch (message.type) {
    case "output":
      return typeof message.data === "string" ? { type: "output", data: message.data } : null;
    case "state":
      return isTerminal(message.terminal) ? { type: "state", terminal: message.terminal } : null;
    case "input_rejected":
      return {
        type: "input_rejected",
        reason: typeof message.reason === "string" ? message.reason : "",
      };
    default:
      return null;
  }
}

function isTerminal(value: unknown): value is Terminal {
  if (typeof value !== "object" || value === null) return false;
  const terminal = value as Record<string, unknown>;
  return (
    typeof terminal.id === "string" &&
    typeof terminal.title === "string" &&
    typeof terminal.status === "string" &&
    typeof terminal.environment === "object" &&
    terminal.environment !== null
  );
}

export type TerminalConnectionState = "connecting" | "open" | "reconnecting" | "closed";

export interface TerminalSocketHandlers {
  /**
   * The socket (re)connected. The server replays its scrollback right after, so the view must be
   * cleared first or the replay duplicates what is already on screen.
   */
  onReset: () => void;
  onOutput: (data: string) => void;
  onState: (terminal: Terminal) => void;
  /** `reason` is the backend's code: `agent_in_control` or `terminal_exited`. */
  onInputRejected: (reason: string) => void;
  onConnectionChange: (state: TerminalConnectionState) => void;
  /** The server closed the socket with 4401/4403: the browser session is over. */
  onSessionEnd: (reason: SessionEndReason) => void;
}

export interface TerminalSocketOptions {
  createSocket?: WebSocketFactory;
  backoff?: BackoffOptions;
  url?: string;
  reconnect?: boolean;
  /** Checks the browser session over REST after repeated failed handshakes (see `socket.ts`). */
  checkSession?: () => void;
}

/**
 * One terminal session's socket (architecture.md §4.3). Reconnects until disposed, except after
 * the server reports the session as exited, closes it as gone (1000 terminal closed, 4404 not
 * found) or rejects the browser session (4401/4403).
 */
export class TerminalSocket {
  private readonly socket: ReconnectingSocket;
  private readonly handlers: TerminalSocketHandlers;
  private size: { cols: number; rows: number } | null = null;
  private exited = false;
  private hasConnected = false;

  constructor(terminalId: string, handlers: TerminalSocketHandlers, options: TerminalSocketOptions = {}) {
    this.handlers = handlers;
    this.socket = new ReconnectingSocket({
      url: options.url ?? websocketUrl(terminalSocketPath(terminalId)),
      createSocket: options.createSocket,
      backoff: options.backoff,
      shouldReconnect: (code) => {
        const sessionEnd = sessionEndFromClose(code);
        if (sessionEnd) {
          this.handlers.onSessionEnd(sessionEnd);
          return false;
        }
        if (code === WS_CLOSE.normal || code === WS_CLOSE.notFound) return false;
        return options.reconnect !== false && !this.exited;
      },
      onHandshakeFailure: (failures) => {
        if (failures >= SESSION_CHECK_AFTER_FAILURES) options.checkSession?.();
      },
      onOpen: () => {
        this.hasConnected = true;
        this.handlers.onReset();
        if (this.size) this.sendMessage({ type: "resize", ...this.size });
      },
      onMessage: (text) => this.handleMessage(text),
      onStatus: (status) => this.handlers.onConnectionChange(this.connectionState(status)),
    });
  }

  connect(): void {
    this.socket.start();
  }

  /**
   * Sends keystrokes or a paste, a large paste as several frames in order; returns false (input
   * dropped) while disconnected.
   */
  sendInput(data: string): boolean {
    for (const chunk of splitInput(data)) {
      if (!this.sendMessage({ type: "input", data: chunk })) return false;
    }
    return true;
  }

  submitSshPassword(attempt: number, data: string, remember: boolean): boolean {
    return this.sendMessage({ type: "ssh_password", attempt, data, ...(remember && { remember }) });
  }

  /** Remembers the size and sends it now (if connected) and after every reconnect. */
  resize(cols: number, rows: number): void {
    if (cols <= 0 || rows <= 0) return;
    if (this.size?.cols === cols && this.size.rows === rows) return;
    this.size = { cols, rows };
    this.sendMessage({ type: "resize", cols, rows });
  }

  retryNow(): void {
    this.socket.retryNow();
  }

  dispose(): void {
    this.socket.stop();
  }

  private sendMessage(message: TerminalClientMessage): boolean {
    return this.socket.send(JSON.stringify(message));
  }

  private handleMessage(text: string): void {
    const message = parseTerminalMessage(text);
    if (!message) return;
    switch (message.type) {
      case "output":
        this.handlers.onOutput(message.data);
        break;
      case "state":
        this.exited = message.terminal.status === "exited";
        this.handlers.onState(message.terminal);
        break;
      case "input_rejected":
        this.handlers.onInputRejected(message.reason);
        break;
    }
  }

  private connectionState(status: SocketStatus): TerminalConnectionState {
    switch (status) {
      case "open":
        return "open";
      case "connecting":
        return this.hasConnected ? "reconnecting" : "connecting";
      case "waiting":
        return "reconnecting";
      case "stopped":
        return "closed";
    }
  }
}
