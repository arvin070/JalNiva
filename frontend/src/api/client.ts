/** Fetch wrapper that understands the backend's error envelope and bearer auth. */

export const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "/api/v1";

export interface ApiErrorBody {
  code: string;
  message: string;
  details?: unknown;
  request_id?: string | null;
}

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly body: ApiErrorBody,
  ) {
    super(body.message);
    this.name = "ApiError";
  }
}

export interface RequestOptions {
  method?: string;
  body?: unknown;
  token?: string | null;
  fetchImpl?: typeof fetch;
}

export async function apiRequest<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, token, fetchImpl = fetch } = opts;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;

  let res: Response;
  try {
    res = await fetchImpl(`${API_BASE}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin", // the refresh cookie is httpOnly and same-origin
    });
  } catch {
    throw new ApiError(0, { code: "network_error", message: "Backend is unreachable" });
  }
  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const err: ApiErrorBody = data?.error ?? { code: "http_error", message: `HTTP ${res.status}` };
    throw new ApiError(res.status, err);
  }
  return data as T;
}

export const apiGet = <T>(path: string, fetchImpl?: typeof fetch) =>
  apiRequest<T>(path, { fetchImpl });

/** Authenticated binary download (models, exports). */
export async function apiBinary(path: string, token: string | null,
                                fetchImpl: typeof fetch = fetch): Promise<ArrayBuffer> {
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  let res: Response;
  try {
    res = await fetchImpl(`${API_BASE}${path}`, { headers, credentials: "same-origin" });
  } catch {
    throw new ApiError(0, { code: "network_error", message: "Backend is unreachable" });
  }
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    throw new ApiError(res.status, data?.error ?? { code: "http_error", message: `HTTP ${res.status}` });
  }
  return res.arrayBuffer();
}
