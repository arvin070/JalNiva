/** Data hooks over the authenticated session: every screen reads live API data. */
import { useCallback, useEffect, useRef, useState } from "react";
import { session } from "../auth/session";
import { API_BASE, ApiError } from "./client";

export interface ApiState<T> {
  data: T | null;
  error: unknown;
  loading: boolean;
  reload: () => void;
}

/** GET `path` (null = skip). Re-fetches when the path changes; stale responses are dropped. */
export function useApi<T>(path: string | null): ApiState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [tick, setTick] = useState(0);
  const seq = useRef(0);

  useEffect(() => {
    if (!path) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    const mine = ++seq.current;
    setLoading(true);
    setError(null);
    session
      .request<T>(path)
      .then((d) => mine === seq.current && setData(d))
      .catch((e) => {
        if (mine !== seq.current) return;
        setData(null);
        setError(e);
      })
      .finally(() => mine === seq.current && setLoading(false));
  }, [path, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { data, error, loading, reload };
}

export const post = <T>(path: string, body?: unknown) =>
  session.request<T>(path, { method: "POST", body });
export const put = <T>(path: string, body?: unknown) =>
  session.request<T>(path, { method: "PUT", body });

/** Multipart upload with the current access token (refreshing once on 401). */
export async function upload<T>(path: string, form: FormData): Promise<T> {
  const send = (token: string | null) =>
    fetch(`${API_BASE}${path}`, {
      method: "POST",
      body: form,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      credentials: "same-origin",
    });
  let res = await send(session.accessToken);
  if (res.status === 401) {
    const t = await session.refresh();
    res = await send(t?.access_token ?? null);
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, data?.error ?? { code: "http_error", message: `HTTP ${res.status}` });
  return data as T;
}

/** Download an authenticated file and save it under `name`. */
export async function download(path: string, name: string): Promise<void> {
  const buf = await session.binary(path);
  const url = URL.createObjectURL(new Blob([buf]));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Authenticated image/SVG as an object URL for <img src>. */
export function useBlobUrl(path: string | null, type = "image/svg+xml"): { url: string | null; error: unknown } {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    let made: string | null = null;
    setUrl(null);
    setError(null);
    session
      .binary(path)
      .then((buf) => {
        if (!alive) return;
        made = URL.createObjectURL(new Blob([buf], { type }));
        setUrl(made);
      })
      .catch((e) => alive && setError(e));
    return () => {
      alive = false;
      if (made) URL.revokeObjectURL(made);
    };
  }, [path, type]);
  return { url, error };
}
