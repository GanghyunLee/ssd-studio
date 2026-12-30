import { expect, it, vi } from "vitest";
import { pollRead } from "./startRead";

it("skips discarded polls, waits for completion, retries errors and stops on a final result", async () => {
  vi.useFakeTimers();
  try {
    let finish!: (value: string) => void;
    const load = vi.fn(async () => "done")
      .mockImplementationOnce(() => new Promise<string>(resolve => { finish = resolve; }))
      .mockRejectedValueOnce(new Error("offline"));
    const accept = vi.fn((state: string) => state === "done" ? undefined : 1000);
    const fail = vi.fn(() => 5000);
    pollRead(load, accept, fail)();
    const stop = pollRead(load, accept, fail);
    await vi.advanceTimersByTimeAsync(10000);
    expect(load).toHaveBeenCalledTimes(1);
    finish("running");
    await vi.advanceTimersByTimeAsync(1000);
    expect(fail).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(4999);
    expect(load).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(10000);
    expect(load).toHaveBeenCalledTimes(3);
    expect(accept).toHaveBeenLastCalledWith("done");
    stop();
  } finally {
    vi.useRealTimers();
  }
});
