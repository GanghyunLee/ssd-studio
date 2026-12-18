import { describe, expect, it } from "vitest";
import { isTerminalReply, REPLAY_FRAME_WINDOW_MS, ReplayGuard } from "./terminalInput";

describe("isTerminalReply", () => {
  it.each([
    ["cursor position report", "\x1b[12;40R"],
    ["device status", "\x1b[0n"],
    ["primary device attributes", "\x1b[?1;2c"],
    ["secondary device attributes", "\x1b[>0;276;0c"],
    ["focus in", "\x1b[I"],
    ["focus out", "\x1b[O"],
    ["mode report", "\x1b[?2004;2$y"],
    ["ANSI mode report", "\x1b[4;2$y"],
    ["window size report", "\x1b[8;30;120t"],
    ["OSC colour report (BEL)", "\x1b]11;rgb:1e1e/1e1e/1e1e\x07"],
    ["OSC colour report (ST)", "\x1b]10;rgb:d4d4/d4d4/d4d4\x1b\\"],
    ["DECRQSS reply", "\x1bP1$r0m\x1b\\"],
    ["several replies in one chunk", "\x1b[?1;2c\x1b[3;1R"],
  ])("treats a %s as automatic", (_name, data) => {
    expect(isTerminalReply(data)).toBe(true);
  });

  it.each([
    ["a letter", "a"],
    ["Enter", "\r"],
    ["Korean IME text", "한글"],
    ["an arrow key", "\x1b[A"],
    ["a function key", "\x1b[15~"],
    ["a paste", "\x1b[200~ls -la\x1b[201~"],
    ["Ctrl+C", "\x03"],
    ["a reply followed by typing", "\x1b[3;1Rls"],
  ])("treats %s as user input", (_name, data) => {
    expect(isTerminalReply(data)).toBe(false);
  });
});

describe("ReplayGuard", () => {
  function guard() {
    let now = 1_000;
    const replay = new ReplayGuard(() => now);
    return { replay, advance: (ms: number) => (now += ms) };
  }

  it("drops replies from the reset until the replay frame is parsed", () => {
    const { replay } = guard();
    expect(replay.dropsReplies()).toBe(false);
    replay.reset();
    expect(replay.dropsReplies()).toBe(true);
    replay.state();
    const parsed = replay.output();
    expect(parsed).toBeTypeOf("function");
    // Live output behind the replay does not end the replay early.
    expect(replay.output()).toBeNull();
    expect(replay.dropsReplies()).toBe(true);
    parsed!();
    expect(replay.dropsReplies()).toBe(false);
    // Only the first frame after the snapshot is the replay; later state frames change nothing.
    replay.state();
    expect(replay.output()).toBeNull();
    expect(replay.dropsReplies()).toBe(false);
  });

  it("treats output as live when no replay follows the snapshot (empty scrollback)", () => {
    const { replay, advance } = guard();
    replay.reset();
    replay.state();
    advance(REPLAY_FRAME_WINDOW_MS + 1);
    expect(replay.dropsReplies()).toBe(false);
    expect(replay.output()).toBeNull();
  });

  it("ignores the parse callback of a replay from an earlier connection", () => {
    const { replay } = guard();
    replay.reset();
    replay.state();
    const stale = replay.output()!;
    replay.reset();
    replay.state();
    const current = replay.output()!;
    stale();
    expect(replay.dropsReplies()).toBe(true);
    current();
    expect(replay.dropsReplies()).toBe(false);
  });

  it("stops waiting for a snapshot that never comes", () => {
    const { replay, advance } = guard();
    replay.reset();
    advance(5_001);
    expect(replay.dropsReplies()).toBe(false);
  });
});
