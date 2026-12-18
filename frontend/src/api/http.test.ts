import { describe, expect, it, vi } from "vitest";
import { createFetchMock, jsonResponse } from "../test/harness";
import { ApiError, createHttpClient } from "./http";

function client(routes: Parameters<typeof createFetchMock>[0], onUnauthorized = vi.fn()) {
  const { fetch, calls } = createFetchMock(routes);
  return { http: createHttpClient({ baseUrl: "/api/studio/", fetch, onUnauthorized }), calls, onUnauthorized };
}

describe("createHttpClient", () => {
  it("sends JSON bodies with the method, base path and query", async () => {
    const { http, calls } = client({ "POST /api/studio/things": { id: "1" } });
    const result = await http.post<{ id: string }>("/things", { name: "a" }, { query: { force: true, skip: undefined } });
    expect(result).toEqual({ id: "1" });
    expect(calls).toEqual([{ method: "POST", path: "/api/studio/things", search: "?force=true", body: { name: "a" } }]);
  });

  it("sets JSON headers and same-origin credentials", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({}));
    const http = createHttpClient({ baseUrl: "/api/studio", fetch: fetchMock as unknown as typeof fetch });
    await http.patch("/x", { a: 1 });
    const init = (fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1];
    const headers = new Headers(init.headers);
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("Accept")).toBe("application/json");
    expect(init.credentials).toBe("same-origin");
    expect(init.body).toBe('{"a":1}');
  });

  it("returns undefined for 204 and empty bodies", async () => {
    const { http } = client({
      "DELETE /api/studio/a": () => new Response(null, { status: 204 }),
      "DELETE /api/studio/b": () => new Response("", { status: 200 }),
    });
    await expect(http.delete("/a")).resolves.toBeUndefined();
    await expect(http.delete("/b")).resolves.toBeUndefined();
  });

  it("maps the backend error shape to ApiError", async () => {
    const { http } = client({
      "POST /api/studio/projects": () =>
        jsonResponse({ error: { code: "invalid_request", message: "경로가 없습니다" } }, 422),
    });
    const error = await http.post("/projects", { path: "x" }).catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ code: "invalid_request", message: "경로가 없습니다", status: 422 });
  });

  it("falls back to an HTTP error when the body is not the error shape", async () => {
    const { http } = client({ "GET /api/studio/x": () => new Response("boom", { status: 500 }) });
    await expect(http.get("/x")).rejects.toMatchObject({ code: "http", status: 500 });
  });

  it("reports network failures with status 0", async () => {
    const fetchMock = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    });
    const http = createHttpClient({ baseUrl: "/api/studio", fetch: fetchMock as unknown as typeof fetch });
    await expect(http.get("/x")).rejects.toMatchObject({ code: "network", status: 0 });
  });

  it("rethrows aborts unchanged", async () => {
    const controller = new AbortController();
    const fetchMock = vi.fn(async () => {
      controller.abort();
      throw new DOMException("aborted", "AbortError");
    });
    const http = createHttpClient({ baseUrl: "/api/studio", fetch: fetchMock as unknown as typeof fetch });
    await expect(http.get("/x", { signal: controller.signal })).rejects.toMatchObject({ name: "AbortError" });
  });

  it("reports invalid JSON on success", async () => {
    const { http } = client({ "GET /api/studio/x": () => new Response("{not json", { status: 200 }) });
    await expect(http.get("/x")).rejects.toMatchObject({ code: "invalid_response" });
  });

  it("calls onUnauthorized on 401 and rejects with code unauthorized", async () => {
    const { http, onUnauthorized } = client({
      "GET /api/studio/projects": () => jsonResponse({ error: { code: "unauthenticated", message: "no" } }, 401),
    });
    await expect(http.get("/projects")).rejects.toMatchObject({ code: "unauthorized", status: 401 });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    expect(onUnauthorized).toHaveBeenCalledWith("expired");
  });

  it("reports the auth layer's 403 as forbidden, other 403s only as errors", async () => {
    const { http, onUnauthorized } = client({
      "GET /api/studio/projects": () => jsonResponse({ error: { code: "forbidden", message: "origin" } }, 403),
      "GET /api/studio/other": () => jsonResponse({ error: { code: "not_allowed", message: "x" } }, 403),
    });
    await expect(http.get("/other")).rejects.toMatchObject({ code: "not_allowed", status: 403 });
    expect(onUnauthorized).not.toHaveBeenCalled();
    await expect(http.get("/projects")).rejects.toMatchObject({ code: "forbidden", status: 403 });
    expect(onUnauthorized).toHaveBeenCalledWith("forbidden");
  });
});
