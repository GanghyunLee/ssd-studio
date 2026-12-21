/** HTTP transport for `/api/studio` with the backend's `{error: {code, message}}` shape. */

import type { SessionEndReason } from "./session";

export const API_ERROR_CODES = {
  network: "network",
  unauthorized: "unauthorized",
  forbidden: "forbidden",
  /** `DELETE …/worktrees/{ws}`: a terminal still runs in it (retry with `close_terminals`). */
  worktreeInUse: "worktree_in_use",
  invalidResponse: "invalid_response",
  http: "http",
} as const;

export class ApiError extends Error {
  readonly code: string;
  /** HTTP status; `0` when the request never reached the server. */
  readonly status: number;

  constructor(code: string, message: string, status: number, options?: ErrorOptions) {
    super(message, options);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
  }
}

/** Human-readable message for any thrown value (for inline error text). */
export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return "알 수 없는 오류가 발생했습니다.";
}

export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

export type Query = Record<string, string | number | boolean | null | undefined>;

export interface RequestOptions {
  query?: Query;
  signal?: AbortSignal;
}

export interface UploadOptions extends RequestOptions {
  onProgress?: (loadedBytes: number) => void;
}

export interface HttpClient {
  get<T>(path: string, options?: RequestOptions): Promise<T>;
  post<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T>;
  put<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T>;
  patch<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T>;
  delete<T = void>(path: string, options?: RequestOptions): Promise<T>;
  upload<T>(path: string, body: Blob, options?: UploadOptions): Promise<T>;
}

export interface HttpClientOptions {
  /** Prefix for every path, e.g. `/api/studio`. */
  baseUrl: string;
  fetch?: typeof fetch;
  /**
   * Called on every HTTP 401 (expired or missing session cookie) and on the auth layer's 403
   * (request from a Host/Origin the server does not allow).
   */
  onUnauthorized?: (reason: SessionEndReason) => void;
}

type Method = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export function createHttpClient(options: HttpClientOptions): HttpClient {
  const baseUrl = options.baseUrl.replace(/\/+$/, "");
  const fetchImpl: typeof fetch = options.fetch ?? ((input, init) => globalThis.fetch(input, init));

  async function send<T>(
    method: Method,
    path: string,
    body: unknown,
    { query, signal }: RequestOptions = {},
  ): Promise<T> {
    const headers = new Headers({ Accept: "application/json" });
    if (body !== undefined) headers.set("Content-Type", "application/json");

    let response: Response;
    try {
      response = await fetchImpl(`${baseUrl}${path}${queryString(query)}`, {
        method,
        headers,
        body: body === undefined ? null : JSON.stringify(body),
        credentials: "same-origin",
        signal: signal ?? null,
      });
    } catch (error) {
      if (signal?.aborted) throw error;
      throw networkError(error);
    }
    return readResponse<T>(response);
  }

  async function readResponse<T>(response: Response): Promise<T> {
    if (response.status === 401) {
      options.onUnauthorized?.("expired");
      throw new ApiError(
        API_ERROR_CODES.unauthorized,
        "세션이 만료되었습니다.",
        401,
      );
    }
    if (!response.ok) {
      const error = await errorFromResponse(response);
      if (response.status === 403 && error.code === API_ERROR_CODES.forbidden) options.onUnauthorized?.("forbidden");
      throw error;
    }
    if (response.status === 204) return undefined as T;

    const text = await response.text();
    if (text === "") return undefined as T;
    try {
      return JSON.parse(text) as T;
    } catch (error) {
      throw new ApiError(
        API_ERROR_CODES.invalidResponse,
        "서버 응답을 해석할 수 없습니다.",
        response.status,
        { cause: error },
      );
    }
  }

  async function upload<T>(path: string, body: Blob, { query, signal, onProgress }: UploadOptions = {}) {
    signal?.throwIfAborted();
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    const response = await new Promise<Response>((resolve, reject) => {
      xhr.upload.onprogress = (event) => onProgress?.(event.loaded);
      xhr.upload.onload = () => onProgress?.(body.size);
      xhr.onload = () => {
        const text = [204, 205, 304].includes(xhr.status) ? null : xhr.responseText;
        resolve(new Response(text, { status: xhr.status }));
      };
      xhr.onerror = () => reject(networkError());
      xhr.onabort = () => reject(signal?.reason ?? new DOMException("Upload aborted", "AbortError"));
      xhr.open("POST", `${baseUrl}${path}${queryString(query)}`);
      xhr.setRequestHeader("Accept", "application/json");
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      signal?.addEventListener("abort", abort, { once: true });
      xhr.send(body);
    }).finally(() => signal?.removeEventListener("abort", abort));
    return readResponse<T>(response);
  }

  return {
    get: (path, options) => send("GET", path, undefined, options),
    post: (path, body, options) => send("POST", path, body, options),
    put: (path, body, options) => send("PUT", path, body, options),
    patch: (path, body, options) => send("PATCH", path, body, options),
    delete: (path, options) => send("DELETE", path, undefined, options),
    upload,
  };
}

function networkError(cause?: unknown): ApiError {
  return new ApiError(API_ERROR_CODES.network, "SSD Studio 서버에 연결할 수 없습니다.", 0, { cause });
}

export function queryString(query: Query | undefined): string {
  if (!query) return "";
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null) continue;
    params.set(key, String(value));
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}

async function errorFromResponse(response: Response): Promise<ApiError> {
  const fallback = new ApiError(
    API_ERROR_CODES.http,
    `요청이 실패했습니다 (HTTP ${response.status}).`,
    response.status,
  );
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    return fallback;
  }
  const error = (payload as { error?: { code?: unknown; message?: unknown } } | null)?.error;
  if (typeof error?.code !== "string" || typeof error.message !== "string") return fallback;
  return new ApiError(error.code, error.message, response.status);
}
