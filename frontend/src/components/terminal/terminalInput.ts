/**
 * Replies xterm.js generates by itself through `onData` (cursor position and device attribute
 * reports, focus in/out, window and colour reports, DECRQM/DECRQSS answers). They are sent to the
 * server as `input` like keystrokes; the server forwards them to the program even while the agent
 * is in control (the same rule as `_TERMINAL_REPLY` in `terminal/session.py`, plus DCS replies).
 */
const TERMINAL_REPLY = new RegExp(
  "^(?:" +
    [
      "\\x1b\\[[IO]", // focus in / out
      "\\x1b\\[[?>=]?[\\d;]*c", // device attributes (DA1/DA2/DA3)
      "\\x1b\\[\\??\\d+(?:;\\d+)*[Rn]", // cursor position / device status report
      "\\x1b\\[\\??[\\d;]*\\$y", // DECRQM mode report (DEC private and ANSI modes)
      "\\x1b\\[\\d+(?:;\\d+)*t", // window reports
      "\\x1b\\]\\d+;[^\\x07\\x1b]*(?:\\x07|\\x1b\\\\)", // OSC colour reports
      "\\x1bP[^\\x1b]*\\x1b\\\\", // DCS replies (DECRQSS, XTGETTCAP, XTVERSION)
    ].join("|") +
    ")+$",
);

/** True when `data` (one `onData` chunk) consists only of automatic terminal replies. */
export function isTerminalReply(data: string): boolean {
  return TERMINAL_REPLY.test(data);
}

/**
 * How long after the subscription snapshot (`state` frame) an `output` frame still counts as the
 * scrollback replay. The server sends the two back to back; an empty scrollback sends no replay,
 * and the next output is then live.
 */
export const REPLAY_FRAME_WINDOW_MS = 250;
/** Gives up waiting for the snapshot after this long (it always comes first on a healthy socket). */
const SNAPSHOT_WAIT_MS = 5_000;

type ReplayPhase = "idle" | "awaiting-state" | "awaiting-replay" | "writing";

/**
 * Tells xterm's automatic replies to the replayed scrollback apart from live ones.
 *
 * After every (re)connect the server sends a `state` snapshot and then the whole scrollback as one
 * `output` frame. Parsing it makes xterm answer whatever queries are left in it (the server strips
 * only DA, DSR 5/6 and OSC 10-12; DECRQM, DECRQSS and others remain), and those answers would be
 * typed into the current prompt or the command the agent is running. From the reset until xterm
 * has parsed the replay frame (its `write` callback), automatic replies are dropped; keystrokes
 * are never dropped.
 */
export class ReplayGuard {
  private phase: ReplayPhase = "idle";
  private deadline = 0;
  private generation = 0;
  private readonly now: () => number;

  constructor(now: () => number = () => performance.now()) {
    this.now = now;
  }

  /** The socket (re)connected and the view was reset; the snapshot and the replay follow. */
  reset(): void {
    this.generation += 1;
    this.phase = "awaiting-state";
    this.deadline = this.now() + SNAPSHOT_WAIT_MS;
  }

  /** A `state` frame arrived. The first one after a reset is the subscription snapshot. */
  state(): void {
    if (this.phase !== "awaiting-state") return;
    this.phase = "awaiting-replay";
    this.deadline = this.now() + REPLAY_FRAME_WINDOW_MS;
  }

  /**
   * An `output` frame arrived. For the replay frame, returns the function to call once xterm has
   * parsed it (pass it as the `write` callback); `null` for live output.
   */
  output(): (() => void) | null {
    if (this.phase === "awaiting-replay" && this.now() <= this.deadline) {
      this.phase = "writing";
      const generation = this.generation;
      return () => {
        if (this.generation === generation && this.phase === "writing") this.phase = "idle";
      };
    }
    // Live output while the replay is still being parsed stays in "writing": xterm parses writes
    // in order, so the replay's callback runs before this frame's replies are produced.
    if (this.phase !== "writing") this.phase = "idle";
    return null;
  }

  /** Whether an automatic reply produced now answers the replay (and must be dropped). */
  dropsReplies(): boolean {
    switch (this.phase) {
      case "idle":
        return false;
      case "writing":
        return true;
      case "awaiting-state":
      case "awaiting-replay":
        if (this.now() <= this.deadline) return true;
        this.phase = "idle";
        return false;
    }
  }
}
