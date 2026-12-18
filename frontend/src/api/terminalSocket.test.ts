import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { createFakeSocket, FakeWebSocket, terminalFixture } from "../test/harness";
import { backoffDelay, DEFAULT_BACKOFF, websocketUrl } from "./socket";
import {
  MAX_INPUT_CHUNK,
  parseTerminalMessage,
  splitInput,
  TerminalSocket,
  terminalSocketPath,
  type TerminalSocketHandlers,
} from "./terminalSocket";

type H = TerminalSocketHandlers;

function handlers(): { [K in keyof H]: Mock<H[K]> } {
  return {
    onReset: vi.fn<H["onReset"]>(),
    onOutput: vi.fn<H["onOutput"]>(),
    onState: vi.fn<H["onState"]>(),
    onInputRejected: vi.fn<H["onInputRejected"]>(),
    onConnectionChange: vi.fn<H["onConnectionChange"]>(),
    onSessionEnd: vi.fn<H["onSessionEnd"]>(),
  };
}

const noJitter = { ...DEFAULT_BACKOFF, jitter: 0 };

describe("parseTerminalMessage", () => {
  it("parses output, state and input_rejected frames", () => {
    expect(parseTerminalMessage('{"type":"output","data":"hi\\r\\n"}')).toEqual({ type: "output", data: "hi\r\n" });
    const terminal = terminalFixture({ controller: "agent", agent_command: "make" });
    expect(parseTerminalMessage(JSON.stringify({ type: "state", terminal }))).toEqual({ type: "state", terminal });
    expect(parseTerminalMessage('{"type":"input_rejected","reason":"agent"}')).toEqual({
      type: "input_rejected",
      reason: "agent",
    });
    expect(parseTerminalMessage('{"type":"input_rejected"}')).toEqual({ type: "input_rejected", reason: "" });
  });

  it("ignores malformed and unknown frames", () => {
    expect(parseTerminalMessage("not json")).toBeNull();
    expect(parseTerminalMessage("42")).toBeNull();
    expect(parseTerminalMessage('{"type":"output","data":5}')).toBeNull();
    expect(parseTerminalMessage('{"type":"state","terminal":{"id":1}}')).toBeNull();
    expect(parseTerminalMessage('{"type":"bell"}')).toBeNull();
  });
});

describe("splitInput", () => {
  it("keeps short input whole", () => {
    expect(splitInput("dir\r")).toEqual(["dir\r"]);
    expect(splitInput("")).toEqual([""]);
  });

  it("splits at the size but never inside a surrogate pair", () => {
    expect(splitInput("abcdef", 4)).toEqual(["abcd", "ef"]);
    // "😀" is two UTF-16 units; a cut after "ab😀"'s high surrogate moves before the emoji.
    expect(splitInput("abc😀de", 4)).toEqual(["abc", "😀de"]);
    expect(splitInput("😀😀😀", 3)).toEqual(["😀", "😀", "😀"]);
    expect(splitInput("abc😀de", 4).join("")).toBe("abc😀de");
  });
});

describe("websocket helpers", () => {
  it("builds same-origin ws/wss URLs", () => {
    expect(websocketUrl(terminalSocketPath("a b"), { protocol: "http:", host: "127.0.0.1:5173" })).toBe(
      "ws://127.0.0.1:5173/api/studio/terminals/a%20b/ws",
    );
    expect(websocketUrl("/x", { protocol: "https:", host: "h" })).toBe("wss://h/x");
  });

  it("backs off exponentially up to the maximum", () => {
    expect([0, 1, 2, 3, 10].map((attempt) => backoffDelay(attempt, noJitter))).toEqual([500, 1000, 2000, 4000, 10_000]);
    const jittered = backoffDelay(0, DEFAULT_BACKOFF, () => 1);
    expect(jittered).toBe(600);
  });
});

describe("TerminalSocket", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  function connect() {
    const h = handlers();
    const socket = new TerminalSocket("t1", h, { createSocket: createFakeSocket, url: "ws://test/t1", backoff: noJitter });
    socket.connect();
    return { socket, h, ws: FakeWebSocket.last() };
  }

  it("resets the view on open (before the replay) and sends the remembered size", () => {
    const { socket, h, ws } = connect();
    socket.resize(120, 30);
    expect(ws.sent).toEqual([]);
    ws.open();
    expect(h.onReset).toHaveBeenCalledTimes(1);
    expect(ws.sentMessages()).toEqual([{ type: "resize", cols: 120, rows: 30 }]);
    ws.receive({ type: "output", data: "PS> " });
    expect(h.onOutput).toHaveBeenCalledWith("PS> ");
  });

  it("sends input and size changes as JSON frames", () => {
    const { socket, ws } = connect();
    ws.open();
    expect(socket.sendInput("dir\r")).toBe(true);
    socket.resize(100, 40);
    socket.resize(100, 40);
    socket.resize(0, 40);
    expect(ws.sentMessages()).toEqual([
      { type: "input", data: "dir\r" },
      { type: "resize", cols: 100, rows: 40 },
    ]);
  });

  it("drops input while disconnected", () => {
    const { socket } = connect();
    expect(socket.sendInput("x")).toBe(false);
  });

  it("sends a large paste as ordered frames that each stay under the server's frame limit", () => {
    const { socket, ws } = connect();
    ws.open();
    // Escape characters grow sixfold in JSON (\u001b): the worst case for the frame size.
    const paste = "\x1b".repeat(MAX_INPUT_CHUNK) + "x".repeat(MAX_INPUT_CHUNK * 3) + "끝";
    expect(socket.sendInput(paste)).toBe(true);
    const frames = ws.sent.filter((text) => text.includes('"input"'));
    expect(frames).toHaveLength(5);
    for (const frame of frames) expect(frame.length).toBeLessThanOrEqual(262_144);
    const data = frames.map((frame) => (JSON.parse(frame) as { data: string }).data);
    expect(data.join("")).toBe(paste);
  });

  it("asks for a session check after repeated failed handshakes", () => {
    const checkSession = vi.fn();
    const socket = new TerminalSocket("t1", handlers(), {
      createSocket: createFakeSocket,
      url: "ws://test/t1",
      backoff: noJitter,
      checkSession,
    });
    socket.connect();
    FakeWebSocket.last().drop();
    expect(checkSession).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    FakeWebSocket.last().drop();
    expect(checkSession).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(1000);
    FakeWebSocket.last().open(); // an open starts the count again
    FakeWebSocket.last().drop();
    vi.advanceTimersByTime(500);
    FakeWebSocket.last().drop();
    expect(checkSession).toHaveBeenCalledTimes(1);
    socket.dispose();
  });

  it("surfaces input_rejected and state frames", () => {
    const { h, ws } = connect();
    ws.open();
    ws.receive({ type: "input_rejected", reason: "에이전트 실행 중" });
    const terminal = terminalFixture({ controller: "agent" });
    ws.receive({ type: "state", terminal });
    ws.receive("garbage");
    expect(h.onInputRejected).toHaveBeenCalledWith("에이전트 실행 중");
    expect(h.onState).toHaveBeenCalledWith(terminal);
    expect(h.onOutput).not.toHaveBeenCalled();
  });

  it("reconnects with backoff, resets again and resends the size", () => {
    const { socket, h, ws } = connect();
    socket.resize(80, 24);
    ws.open();
    ws.drop();
    expect(h.onConnectionChange).toHaveBeenLastCalledWith("reconnecting");
    expect(FakeWebSocket.instances).toHaveLength(1);

    vi.advanceTimersByTime(499);
    expect(FakeWebSocket.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    const second = FakeWebSocket.last();
    expect(second).not.toBe(ws);

    second.drop(); // failed attempt: next delay doubles
    vi.advanceTimersByTime(999);
    expect(FakeWebSocket.instances).toHaveLength(2);
    vi.advanceTimersByTime(1);
    const third = FakeWebSocket.last();
    third.open();
    expect(h.onReset).toHaveBeenCalledTimes(2);
    expect(third.sentMessages()).toEqual([{ type: "resize", cols: 80, rows: 24 }]);
    expect(h.onConnectionChange).toHaveBeenLastCalledWith("open");
  });

  it("retries immediately on request", () => {
    const { socket, ws } = connect();
    ws.open();
    ws.drop();
    socket.retryNow();
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it("stops reconnecting once the session exited", () => {
    const { h, ws } = connect();
    ws.open();
    ws.receive({ type: "state", terminal: terminalFixture({ status: "exited", exit_code: 0 }) });
    ws.drop();
    vi.advanceTimersByTime(60_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(h.onConnectionChange).toHaveBeenLastCalledWith("closed");
  });

  it("stops when the server closes the terminal (1000) or does not know it (4404)", () => {
    for (const code of [1000, 4404]) {
      FakeWebSocket.reset();
      const { h, ws } = connect();
      ws.open();
      ws.drop(code);
      vi.advanceTimersByTime(60_000);
      expect(FakeWebSocket.instances).toHaveLength(1);
      expect(h.onConnectionChange).toHaveBeenLastCalledWith("closed");
      expect(h.onSessionEnd).not.toHaveBeenCalled();
    }
  });

  it("ends the browser session on 4401/4403 instead of reconnecting", () => {
    const cases = [
      [4401, "expired"],
      [4403, "forbidden"],
    ] as const;
    for (const [code, reason] of cases) {
      FakeWebSocket.reset();
      const { h, ws } = connect();
      ws.open();
      ws.drop(code);
      vi.advanceTimersByTime(60_000);
      expect(h.onSessionEnd).toHaveBeenCalledWith(reason);
      expect(FakeWebSocket.instances).toHaveLength(1);
    }
  });

  it("keeps reconnecting after an overload close (1013)", () => {
    const { ws } = connect();
    ws.open();
    ws.drop(1013);
    vi.advanceTimersByTime(500);
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it("closes and never reconnects after dispose", () => {
    const { socket, ws } = connect();
    ws.open();
    socket.dispose();
    expect(ws.readyState).toBe(3);
    ws.drop();
    vi.advanceTimersByTime(60_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });
});
