/**
 * Token handling.
 *
 * - The access token lives in memory only (never localStorage), so a script injected
 *   into the page cannot read a long-lived credential from storage.
 * - The refresh token is an httpOnly cookie the browser sends to /api/v1/auth only.
 * - Refresh is single-flight: the backend rotates refresh tokens and treats a reused one
 *   as theft, so two parallel refreshes would sign the user out.
 */

import { ApiError, apiBinary, apiRequest, type RequestOptions } from "../api/client";
import type { TokenResponse } from "./types";

export class Session {
  private token: string | null = null;
  private inflight: Promise<TokenResponse | null> | null = null;
  private listeners = new Set<(t: TokenResponse | null) => void>();

  constructor(private readonly fetchImpl: typeof fetch = (...a) => fetch(...a)) {}

  get accessToken(): string | null {
    return this.token;
  }

  onChange(fn: (t: TokenResponse | null) => void): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  private set(t: TokenResponse | null) {
    this.token = t?.access_token ?? null;
    this.listeners.forEach((fn) => fn(t));
  }

  async login(email: string, password: string): Promise<TokenResponse> {
    const t = await apiRequest<TokenResponse>("/auth/login", {
      method: "POST",
      body: { email, password },
      fetchImpl: this.fetchImpl,
    });
    this.set(t);
    return t;
  }

  async register(token: string, full_name: string, password: string): Promise<TokenResponse> {
    const t = await apiRequest<TokenResponse>("/auth/register", {
      method: "POST",
      body: { token, full_name, password },
      fetchImpl: this.fetchImpl,
    });
    this.set(t);
    return t;
  }

  /** Exchange the refresh cookie for a new access token. Null when not signed in. */
  refresh(): Promise<TokenResponse | null> {
    if (!this.inflight) {
      this.inflight = apiRequest<TokenResponse>("/auth/refresh", {
        method: "POST",
        fetchImpl: this.fetchImpl,
      })
        .then((t) => {
          this.set(t);
          return t;
        })
        .catch((e) => {
          if (e instanceof ApiError && e.status === 401) {
            this.set(null);
            return null;
          }
          throw e;
        })
        .finally(() => {
          this.inflight = null;
        });
    }
    return this.inflight;
  }

  async logout(): Promise<void> {
    try {
      await apiRequest<void>("/auth/logout", { method: "POST", fetchImpl: this.fetchImpl });
    } finally {
      this.set(null);
    }
  }

  /** Authenticated request; on 401 refreshes once and retries. */
  async request<T>(path: string, opts: Omit<RequestOptions, "token" | "fetchImpl"> = {}) {
    try {
      return await apiRequest<T>(path, { ...opts, token: this.token, fetchImpl: this.fetchImpl });
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 401) throw e;
      const t = await this.refresh();
      if (!t) throw e;
      return apiRequest<T>(path, { ...opts, token: t.access_token, fetchImpl: this.fetchImpl });
    }
  }

  /** Authenticated binary GET; on 401 refreshes once and retries. */
  async binary(path: string): Promise<ArrayBuffer> {
    try {
      return await apiBinary(path, this.token, this.fetchImpl);
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 401) throw e;
      const t = await this.refresh();
      if (!t) throw e;
      return apiBinary(path, t.access_token, this.fetchImpl);
    }
  }
}

export const session = new Session();
