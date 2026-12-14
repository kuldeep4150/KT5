/* REST client: bearer access token, ONE refresh at a time.
 * The server revokes the whole session if a refresh token is used twice, so
 * concurrent 401s must share a single refresh promise (docs/auth-accounts.md). */
export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message);
  }
}

export interface Tokens { access_token: string; refresh_token: string }

export interface TokenStore {
  load(): Tokens | null;
  save(t: Tokens | null): void;
}

const KEY = "kt5.session";

// localStorage: the login survives reloads, closing the tab and restarting the
// browser. It ends when the user signs out, or when the server's refresh token
// runs out (jwt_refresh_ttl_seconds, 30 days) or the account is suspended.
// A login left in the old per-tab storage is moved over once.
export const browserStore: TokenStore = {
  load() {
    try {
      const now = localStorage.getItem(KEY);
      if (now) return JSON.parse(now);
      const old = sessionStorage.getItem(KEY);
      if (old) { localStorage.setItem(KEY, old); sessionStorage.removeItem(KEY); return JSON.parse(old); }
      return null;
    } catch { return null; }
  },
  save(t) {
    try {
      if (t) localStorage.setItem(KEY, JSON.stringify(t));
      else { localStorage.removeItem(KEY); sessionStorage.removeItem(KEY); }
    } catch { /* storage blocked: session lasts until reload */ }
  },
};

export class ApiClient {
  private tokens: Tokens | null;
  private refreshing: Promise<boolean> | null = null;
  onLogout: () => void = () => {};

  constructor(private store: TokenStore = browserStore, private fetchFn: typeof fetch = (...a) => fetch(...a)) {
    this.tokens = store.load();
  }

  get accessToken(): string | null { return this.tokens?.access_token ?? null; }
  get loggedIn(): boolean { return this.tokens !== null; }

  private set(t: Tokens | null) { this.tokens = t; this.store.save(t); }

  /** `code` is the second step; the server answers MFA_REQUIRED when it is needed. */
  async login(email: string, password: string, code?: string): Promise<void> {
    this.set(await this.raw<Tokens>("POST", "/api/v1/auth/login", { email, password, code: code || undefined }, false));
  }

  /** Switch two-step sign-in on. Other sessions end; this one is named so that it stays. */
  async enableMfa(code: string): Promise<string[]> {
    const r = await this.post<{ recovery_codes: string[] }>("/api/v1/auth/mfa/enable",
      { code, refresh_token: this.tokens?.refresh_token });
    return r.recovery_codes;
  }

  async logout(): Promise<void> {
    const t = this.tokens;
    this.set(null);
    if (t) await this.raw("POST", "/api/v1/auth/logout", { refresh_token: t.refresh_token }, false).catch(() => {});
    this.onLogout();
  }

  refresh(): Promise<boolean> {
    this.refreshing ??= (async () => {
      const t = this.tokens;
      if (!t) return false;
      try {
        const next = await this.raw<Tokens>("POST", "/api/v1/auth/refresh", { refresh_token: t.refresh_token }, false);
        if (this.tokens !== t) {
          // signed out (or in again) while this was in flight: don't resurrect the old session,
          // and revoke the token we were just given
          await this.raw("POST", "/api/v1/auth/logout", { refresh_token: next.refresh_token }, false).catch(() => {});
          return false;
        }
        this.set(next);
        return true;
      } catch (e) {
        if (this.tokens !== t) return false;
        // only a definitive rejection ends the session; a network blip must not
        if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
          this.set(null);
          this.onLogout();
        }
        return false;
      }
    })().finally(() => { this.refreshing = null; });
    return this.refreshing;
  }

  async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const used = this.accessToken;
    try {
      return await this.raw<T>(method, path, body, true);
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 401 || !this.tokens) throw e;
      // someone else may already have refreshed while we were waiting
      if (this.accessToken === used && !(await this.refresh())) throw e;
      return this.raw<T>(method, path, body, true);
    }
  }

  get<T>(path: string) { return this.request<T>("GET", path); }
  post<T>(path: string, body?: unknown) { return this.request<T>("POST", path, body ?? {}); }
  patch<T>(path: string, body: unknown) { return this.request<T>("PATCH", path, body); }
  put<T>(path: string, body: unknown) { return this.request<T>("PUT", path, body); }
  del<T>(path: string) { return this.request<T>("DELETE", path); }

  private async raw<T>(method: string, path: string, body: unknown, auth: boolean): Promise<T> {
    const headers: Record<string, string> = {};
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (auth && this.accessToken) headers.Authorization = `Bearer ${this.accessToken}`;
    let res: Response;
    try {
      res = await this.fetchFn(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    } catch {
      throw new ApiError(0, "NETWORK", "cannot reach the server");
    }
    if (res.status === 204) return undefined as T;
    const data = await res.json().catch(() => null);
    if (!res.ok) {
      const detail = Array.isArray(data?.detail) ? data.detail[0]?.msg : undefined;
      throw new ApiError(res.status, data?.error ?? `HTTP_${res.status}`, data?.message ?? detail ?? res.statusText);
    }
    return data as T;
  }
}

export const api = new ApiClient();
