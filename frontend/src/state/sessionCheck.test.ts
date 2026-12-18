import { afterEach, describe, expect, it, vi } from "vitest";
import { createHttpClient } from "../api/http";
import { createSessionState } from "../api/session";
import { createStudioApi, STUDIO_API_BASE } from "../api/studio";
import { bootstrapFixture, createFetchMock, jsonResponse } from "../test/harness";
import { SESSION_CHECK_INTERVAL_MS, sessionCheckFor } from "./StudioContext";

function setup(bootstrap: () => Response) {
  const session = createSessionState();
  const { fetch, calls } = createFetchMock({ "GET /api/studio/bootstrap": bootstrap });
  const api = createStudioApi(createHttpClient({ baseUrl: STUDIO_API_BASE, fetch, onUnauthorized: session.expire }));
  return { session, calls, check: sessionCheckFor(api) };
}

describe("sessionCheckFor", () => {
  afterEach(() => vi.useRealTimers());

  it.each([
    [401, "unauthenticated", "expired"],
    [403, "forbidden", "forbidden"],
  ] as const)("ends the session on %i", async (status, code, reason) => {
    const { session, check } = setup(() => jsonResponse({ error: { code, message: "x" } }, status));
    check();
    await vi.waitFor(() => expect(session.reason()).toBe(reason));
  });

  it("leaves a valid session alone and asks at most once per interval", async () => {
    vi.useFakeTimers();
    const { session, calls, check } = setup(() => jsonResponse(bootstrapFixture));
    check();
    check();
    await vi.advanceTimersByTimeAsync(SESSION_CHECK_INTERVAL_MS - 1);
    check();
    expect(calls).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    check();
    expect(calls).toHaveLength(2);
    expect(session.isExpired()).toBe(false);
  });
});
