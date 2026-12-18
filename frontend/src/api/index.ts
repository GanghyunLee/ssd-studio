import { createHttpClient } from "./http";
import { createSessionState } from "./session";
import { createStudioApi, STUDIO_API_BASE } from "./studio";

export { ApiError, errorMessage, isAbortError } from "./http";
export type { SessionState } from "./session";
export type { StudioApi } from "./studio";
export * from "./types";

/** App-wide instances. Components receive them through `StudioProvider` (tests pass their own). */
export const sessionState = createSessionState();
export const studioApi = createStudioApi(
  createHttpClient({ baseUrl: STUDIO_API_BASE, onUnauthorized: sessionState.expire }),
);
