import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createFakeSocket, FakeWebSocket } from "../test/harness";
import { parseStudioEvent, StudioEventsSocket } from "./eventsSocket";
import { DEFAULT_BACKOFF } from "./socket";

describe("parseStudioEvent", () => {
  it("accepts the four change events with extra fields", () => {
    expect(parseStudioEvent('{"type":"terminals_changed","terminal_id":"t1"}')).toEqual({
      type: "terminals_changed",
      terminal_id: "t1",
    });
    expect(parseStudioEvent('{"type":"projects_changed"}')).toEqual({ type: "projects_changed" });
  });

  it("rejects unknown types and malformed frames", () => {
    expect(parseStudioEvent('{"type":"hello"}')).toBeNull();
    expect(parseStudioEvent("[")).toBeNull();
    expect(parseStudioEvent("null")).toBeNull();
  });
});

describe("StudioEventsSocket", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    vi.useFakeTimers();
  });
  afterEach(() => vi.useRealTimers());

  it("dispatches events and asks for a resync on every open, the first included", () => {
    const onEvent = vi.fn();
    const onResync = vi.fn();
    const onConnectionChange = vi.fn();
    const events = new StudioEventsSocket(
      { onEvent, onResync, onConnectionChange, onSessionEnd: vi.fn() },
      { createSocket: createFakeSocket, url: "ws://test/events", backoff: { ...DEFAULT_BACKOFF, jitter: 0 } },
    );
    events.start();
    const first = FakeWebSocket.last();
    first.open();
    // Lists fetched before the socket listened may have missed a change.
    expect(onResync).toHaveBeenCalledExactlyOnceWith({ reconnect: false });
    expect(onConnectionChange).toHaveBeenLastCalledWith(true, "open");

    first.receive({ type: "artifacts_changed", project_id: "p1" });
    first.receive({ type: "nope" });
    expect(onEvent).toHaveBeenCalledTimes(1);
    expect(onEvent).toHaveBeenCalledWith({ type: "artifacts_changed", project_id: "p1" });

    first.drop();
    expect(onConnectionChange).toHaveBeenLastCalledWith(false, "waiting");
    vi.advanceTimersByTime(500);
    FakeWebSocket.last().open();
    expect(onResync).toHaveBeenCalledTimes(2);
    expect(onResync).toHaveBeenLastCalledWith({ reconnect: true });
    events.stop();
  });

  it("asks for a session check once handshakes keep failing (a refused session shows as 1006)", () => {
    const checkSession = vi.fn();
    const events = new StudioEventsSocket(
      { onEvent: vi.fn(), onResync: vi.fn(), onConnectionChange: vi.fn(), onSessionEnd: vi.fn() },
      { createSocket: createFakeSocket, url: "ws://test/events", backoff: { ...DEFAULT_BACKOFF, jitter: 0 }, checkSession },
    );
    events.start();
    FakeWebSocket.last().open();
    FakeWebSocket.last().drop(); // a drop after an open is not a handshake failure
    vi.advanceTimersByTime(500);
    FakeWebSocket.last().drop();
    expect(checkSession).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1000);
    FakeWebSocket.last().drop();
    expect(checkSession).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(2000);
    FakeWebSocket.last().drop();
    expect(checkSession).toHaveBeenCalledTimes(2);
    events.stop();
  });

  it("reconnects after a slow-client (1013) or shutdown (1001) close", () => {
    const events = new StudioEventsSocket(
      { onEvent: vi.fn(), onResync: vi.fn(), onConnectionChange: vi.fn(), onSessionEnd: vi.fn() },
      { createSocket: createFakeSocket, url: "ws://test/events", backoff: { ...DEFAULT_BACKOFF, jitter: 0 } },
    );
    events.start();
    FakeWebSocket.last().open();
    FakeWebSocket.last().drop(1013);
    vi.advanceTimersByTime(500);
    FakeWebSocket.last().open();
    FakeWebSocket.last().drop(1001);
    vi.advanceTimersByTime(500);
    expect(FakeWebSocket.instances).toHaveLength(3);
    events.stop();
  });

  it("reports 4401 as an expired session and stops", () => {
    const onSessionEnd = vi.fn();
    const events = new StudioEventsSocket(
      { onEvent: vi.fn(), onResync: vi.fn(), onConnectionChange: vi.fn(), onSessionEnd },
      { createSocket: createFakeSocket, url: "ws://test/events" },
    );
    events.start();
    FakeWebSocket.last().open();
    FakeWebSocket.last().drop(4401);
    vi.advanceTimersByTime(60_000);
    expect(onSessionEnd).toHaveBeenCalledWith("expired");
    expect(FakeWebSocket.instances).toHaveLength(1);
  });
});
