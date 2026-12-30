import { FitAddon } from "@xterm/addon-fit";
import { WebLinksAddon } from "@xterm/addon-web-links";
import { Terminal as XTerm } from "@xterm/xterm";
import { Unplug } from "lucide-react";
import { memo, useContext, useEffect, useEffectEvent, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import type { Terminal } from "../../api";
import { TerminalSocket, type TerminalConnectionState } from "../../api/terminalSocket";
import type { ResolvedTheme } from "../../state/preferences";
import { sessionCheckFor, useStudioDeps } from "../../state/StudioContext";
import { ShellContext } from "../layout/shellContext";
import { Button } from "../ui/Button";
import { isTerminalReply, ReplayGuard } from "./terminalInput";
import { TERMINAL_FONT_FAMILY, xtermTheme } from "./xtermTheme";

const FIT_DEBOUNCE_MS = 50;
const REJECTED_HINT_MS = 2600;
/**
 * Output right after a (re)connect is not new activity: the scrollback replay, or the repaint
 * that follows the size sent on connect.
 */
const QUIET_AFTER_CONNECT_MS = 1000;
/** RIS (full reset). Written in-band, see `onReset`. */
const FULL_RESET = "\x1bc";
/** An `input_rejected` this soon after a keystroke/paste answers it (the server is local). */
const USER_INPUT_WINDOW_MS = 2000;

/** `input_rejected` reason codes from the backend (`ConflictError.code`). */
const REJECTED_REASONS: Record<string, string> = {
  agent_in_control: "에이전트가 이 터미널에서 명령을 실행 중입니다.",
  terminal_exited: "터미널이 종료되었습니다.",
  sudo_finished: "sudo 명령이 이미 종료되었습니다.",
  artifact_idle: "다시 실행 버튼으로 실행 파일을 시작하세요.",
};

export function rejectedReasonText(reason: string): string {
  return REJECTED_REASONS[reason] ?? (reason || REJECTED_REASONS.agent_in_control!);
}

export interface TerminalViewProps {
  terminal: Pick<Terminal, "id" | "environment" | "ssh_password_attempt" | "ssh_password_can_save">;
  /** A one-shot user-only SSH query socket. */
  querySocketUrl?: string;
  /** The visible tab. Hidden views stay mounted (scrollback and state survive tab switches). */
  active: boolean;
  /**
   * Changed to a new positive number by the parent to move keyboard focus into this terminal; `0`
   * when the last request was for another one. Activation alone never takes focus.
   */
  focusRequest: number;
  fontSize: number;
  theme: ResolvedTheme;
  onState: (terminal: Terminal) => void;
  /** Output arrived (used for the background-activity dot). */
  onOutput: (terminalId: string) => void;
  onConnectionChange: (terminalId: string, state: TerminalConnectionState) => void;
  /** Current grid size, so new terminals can start with it. */
  onSize: (cols: number, rows: number) => void;
}

/**
 * One xterm.js instance bound to a terminal socket. The socket replays the server's scrollback
 * on every (re)connect; the view is reset first so nothing is duplicated.
 */
export const TerminalView = memo(function TerminalView(props: TerminalViewProps) {
  const { terminal, querySocketUrl, active, focusRequest, fontSize, theme } = props;
  const { api, createSocket, session } = useStudioDeps();
  const openTerminalLink = useContext(ShellContext)?.openTerminalLink;
  const openLink = useEffectEvent((uri: string) => {
    if (openTerminalLink) openTerminalLink(uri);
    else window.open(uri, "_blank", "noopener,noreferrer");
  });
  const containerRef = useRef<HTMLDivElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const hadPassword = useRef(false);
  const xtermRef = useRef<XTerm | null>(null);
  const fitRef = useRef<(() => void) | null>(null);
  const socketRef = useRef<TerminalSocket | null>(null);
  const callbacks = useRef(props);
  const [connection, setConnection] = useState<TerminalConnectionState>("connecting");
  const rememberPasswordRef = useRef<HTMLInputElement>(null);
  const attempt = !querySocketUrl && connection === "open" ? terminal.ssh_password_attempt : null;
  const [rejected, setRejected] = useState<string | null>(null);
  const rejectedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const initial = useRef({ fontSize, theme });

  useEffect(() => {
    callbacks.current = props;
  });

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return undefined;
    const terminalId = terminal.id;
    const xterm = new XTerm({
      fontFamily: TERMINAL_FONT_FAMILY,
      fontSize: initial.current.fontSize,
      lineHeight: 1.15,
      theme: xtermTheme(initial.current.theme),
      cursorBlink: true,
      scrollback: 10_000,
      macOptionIsMeta: true,
      rightClickSelectsWord: false,
    });
    const fitAddon = new FitAddon();
    xterm.loadAddon(fitAddon);
    xterm.loadAddon(
      new WebLinksAddon((event, uri) => {
        event.preventDefault();
        openLink(uri);
      }),
    );
    xterm.open(container);
    xtermRef.current = xterm;

    let quietUntil = 0;
    let lastUserInput = Number.NEGATIVE_INFINITY;
    const replay = new ReplayGuard();
    let disposed = false;
    const socket = new TerminalSocket(
      terminalId,
      {
        onReset: () => {
          // In-band, unlike `xterm.reset()`: output of the previous connection still queued in
          // xterm is parsed first instead of landing on the cleared screen, and a sequence it left
          // half-parsed is cut off, so the replay neither duplicates nor garbles.
          xterm.write(FULL_RESET);
          replay.reset();
          quietUntil = performance.now() + QUIET_AFTER_CONNECT_MS;
        },
        onOutput: (data) => {
          const replayed = replay.output();
          if (replayed) {
            xterm.write(data, replayed);
            return;
          }
          xterm.write(data);
          if (performance.now() > quietUntil) callbacks.current.onOutput(terminalId);
        },
        onState: (next) => {
          replay.state();
          callbacks.current.onState(next);
        },
        onInputRejected: (reason) => {
          // A rejected automatic reply (focus report on click, CPR after a resize) is not
          // something the user did; telling them their input was dropped would only confuse.
          if (performance.now() - lastUserInput > USER_INPUT_WINDOW_MS) return;
          setRejected(rejectedReasonText(reason));
          if (rejectedTimer.current) clearTimeout(rejectedTimer.current);
          rejectedTimer.current = setTimeout(() => setRejected(null), REJECTED_HINT_MS);
        },
        onConnectionChange: (state) => {
          if (disposed && querySocketUrl) return;
          setConnection(state);
          callbacks.current.onConnectionChange(terminalId, state);
        },
        onSessionEnd: (reason) => session.expire(reason),
      },
      { createSocket, checkSession: sessionCheckFor(api), url: querySocketUrl, reconnect: !querySocketUrl },
    );
    socketRef.current = socket;

    // Copy with Ctrl+C when text is selected (Ctrl+Shift+C always); paste with Ctrl(+Shift)+V
    // goes through the browser's paste event, which xterm handles (bracketed paste included).
    xterm.attachCustomKeyEventHandler((event) => {
      if (event.type !== "keydown") return true;
      // The one-shot SSH prompt is inside a dialog. Keep navigation keys out of the PTY.
      if (querySocketUrl && (event.key === "Tab" || event.key === "Escape")) return false;
      const modifier = event.ctrlKey || event.metaKey;
      const key = event.key.toLowerCase();
      if (modifier && key === "c" && (event.shiftKey || xterm.hasSelection())) {
        if (xterm.hasSelection()) {
          void navigator.clipboard?.writeText(xterm.getSelection()).catch(() => undefined);
          if (!event.shiftKey) xterm.clearSelection();
        }
        event.preventDefault();
        return false;
      }
      if (modifier && key === "v") return false;
      return true;
    });

    // Everything xterm emits goes to the server, its own replies (CPR, DA, focus reports) included:
    // the program asked for them. Not so for replies to queries in the replayed scrollback: those
    // were answered long ago. Only rejections of what the user typed or pasted are explained.
    const dataSubscription = xterm.onData((data) => {
      if (passwordRef.current) return;
      if (isTerminalReply(data)) {
        if (replay.dropsReplies()) return;
      } else {
        lastUserInput = performance.now();
      }
      socket.sendInput(data);
    });
    const resizeSubscription = xterm.onResize(({ cols, rows }) => {
      socket.resize(cols, rows);
      callbacks.current.onSize(cols, rows);
    });

    const fit = () => {
      // Skip while the container has no box (collapsed panel, detached): fit would produce 0×0.
      if (container.clientWidth < 20 || container.clientHeight < 20) return;
      try {
        fitAddon.fit();
      } catch {
        // Renderer not ready yet; the next resize fits again.
      }
    };
    fitRef.current = fit;
    fit();
    socket.resize(xterm.cols, xterm.rows);
    if (querySocketUrl) {
      // A one-shot socket starts SSH on the server. Skip StrictMode's discarded mount.
      queueMicrotask(() => { if (!disposed) socket.connect(); });
    } else {
      socket.connect();
    }

    // Leading and trailing fit: a one-off change (the agent banner opening or closing) is fitted in
    // the same frame, before paint, so the text never shows pushed down or cut off; a drag of the
    // panel splitter is still fitted at its start and once more after it settles.
    let timer: ReturnType<typeof setTimeout> | null = null;
    const observer = new ResizeObserver(() => {
      if (timer) clearTimeout(timer);
      else fit();
      timer = setTimeout(() => {
        timer = null;
        fit();
      }, FIT_DEBOUNCE_MS);
    });
    observer.observe(container);

    return () => {
      if (timer) clearTimeout(timer);
      if (rejectedTimer.current) clearTimeout(rejectedTimer.current);
      observer.disconnect();
      dataSubscription.dispose();
      resizeSubscription.dispose();
      disposed = true;
      socket.dispose();
      xterm.dispose();
      xtermRef.current = null;
      socketRef.current = null;
      fitRef.current = null;
    };
  }, [terminal.id, querySocketUrl, api, createSocket, session]);

  // OSC 8 links (labels with a hidden destination) bypass WebLinksAddon.
  useEffect(() => {
    const xterm = xtermRef.current;
    if (!xterm) return;
    xterm.options.linkHandler = openTerminalLink ? {
      activate: (event, uri) => {
        event.preventDefault();
        openTerminalLink(uri);
      },
    } : null;
  }, [openTerminalLink, terminal.id, querySocketUrl, api, createSocket, session]);

  useEffect(() => {
    const xterm = xtermRef.current;
    if (!xterm || xterm.options.fontSize === fontSize) return;
    xterm.options.fontSize = fontSize;
    fitRef.current?.();
  }, [fontSize]);

  useEffect(() => {
    if (xtermRef.current) xtermRef.current.options.theme = xtermTheme(theme);
  }, [theme]);

  useEffect(() => {
    if (active) fitRef.current?.();
  }, [active]);

  useEffect(() => {
    if (active && focusRequest > 0) (passwordRef.current ?? xtermRef.current)?.focus();
    // Only a request for this terminal moves focus (not its activation: arrow keys in the tab
    // list show a terminal while focus stays on the tabs).
  }, [focusRequest]);

  useLayoutEffect(() => {
    const input = passwordRef.current;
    const focused = document.activeElement;
    if (active && (focused === document.body || focused === xtermRef.current?.textarea)) {
      if (input) input.focus();
      else if (hadPassword.current) xtermRef.current?.focus();
    }
    hadPassword.current = !!input;
  }, [attempt, active]);

  return (
    <div className="ss-terminal-view" data-theme={theme}>
      <div ref={containerRef} className="ss-terminal-view__xterm"
        onFocus={() => passwordRef.current?.focus()} />
      {attempt && (
        <form className="ss-terminal-password" key={attempt} onSubmit={(event) => {
          event.preventDefault();
          const field = passwordRef.current;
          const remember = rememberPasswordRef.current?.checked === true;
          if (field && !field.readOnly && socketRef.current?.submitSshPassword(attempt, field.value, remember)) {
            field.value = "";
            field.readOnly = true;
          }
        }}>
          <code>{terminal.environment.detail || terminal.environment.label}</code>
          <label>SSH 비밀번호 ({attempt}/5)
            <input
              ref={passwordRef}
              className="ss-input"
              type="password"
              lang="en"
              autoCapitalize="off"
              autoComplete="off"
              spellCheck={false}
              maxLength={4096}
              onKeyDown={(event) => {
                const field = event.currentTarget;
                if (event.nativeEvent.isComposing) {
                  if (event.key === "Enter") event.preventDefault();
                  return;
                }
                if (field.readOnly) return;
                if (event.ctrlKey && event.key.toLowerCase() === "c" &&
                  field.selectionStart === field.selectionEnd) {
                  event.preventDefault();
                  field.value = "";
                  socketRef.current?.sendInput("\x03");
                } else {
                  preferEnglishKey(event);
                }
              }}
            />
          </label>
          {terminal.ssh_password_can_save && <label>
            <input ref={rememberPasswordRef} type="checkbox" /> 비밀번호 저장
          </label>}
          <Button type="submit" size="sm">연결</Button>
        </form>
      )}
      {active && connection === "reconnecting" && (
        <div className="ss-terminal-view__connection" role="status">
          <Unplug size={13} aria-hidden />
          <span>터미널 연결 끊김 · 재연결 중…</span>
          <button type="button" className="ss-link-button" onClick={() => socketRef.current?.retryNow()}>
            지금 재연결
          </button>
        </div>
      )}
      {active && rejected && (
        <div className="ss-terminal-view__rejected" role="status">
          입력이 전달되지 않았습니다 · {rejected}
        </div>
      )}
    </div>
  );
});

// Some IMEs still intercept the first letter in a native password field. Handle only
// physical letter keys before composition starts. Pasted passwords are never rewritten.
function preferEnglishKey(event: KeyboardEvent<HTMLInputElement>) {
  if (event.key !== "Process" || !/^Key[A-Z]$/.test(event.code) ||
      event.ctrlKey || event.altKey || event.metaKey) return;
  event.preventDefault();
  const input = event.currentTarget;
  const upper = event.shiftKey !== event.getModifierState("CapsLock");
  const letter = event.code.slice(3);
  if (input.value.length < input.maxLength || input.selectionStart !== input.selectionEnd) {
    input.setRangeText(upper ? letter : letter.toLowerCase(), input.selectionStart!, input.selectionEnd!, "end");
  }
}
