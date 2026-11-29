import { describe, expect, it, vi } from "vitest";
import { ApiClient, ApiError, type Tokens, type TokenStore } from "./client";

function memoryStore(initial: Tokens | null): TokenStore & { value: Tokens | null } {
  return {
    value: initial,
    load() { return this.value; },
    save(t) { this.value = t; },
  };
}
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

/** Server that accepts only `valid` and rotates tokens on refresh, revoking on reuse. */
function fakeServer(opts: { refreshStatus?: number } = {}) {
  let n = 1;
  let valid = "access-1";
  const used = new Set<string>();
  const calls = { refresh: 0, data: 0 };
  const fetchFn = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    await new Promise((r) => setTimeout(r, 5));
    if (String(url).endsWith("/auth/refresh")) {
      calls.refresh++;
      const { refresh_token } = JSON.parse(String(init?.body));
      if (opts.refreshStatus) return json(opts.refreshStatus, { error: "X", message: "no" });
      if (used.has(refresh_token)) return json(401, { error: "REFRESH_TOKEN_REUSED", message: "revoked" });
      used.add(refresh_token);
      n++;
      valid = `access-${n}`;
      return json(200, { access_token: valid, refresh_token: `refresh-${n}` });
    }
    calls.data++;
    const auth = (init?.headers as Record<string, string>).Authorization;
    return auth === `Bearer ${valid}` ? json(200, { ok: true }) : json(401, { error: "INVALID_TOKEN", message: "expired" });
  }) as unknown as typeof fetch;
  return { fetchFn, calls };
}

describe("ApiClient", () => {
  it("refreshes ONCE for many concurrent 401s (a second refresh would revoke the session)", async () => {
    const server = fakeServer();
    const store = memoryStore({ access_token: "expired", refresh_token: "refresh-1" });
    const client = new ApiClient(store, server.fetchFn);
    const results = await Promise.all(Array.from({ length: 6 }, () => client.get<{ ok: boolean }>("/api/x")));
    expect(results.every((r) => r.ok)).toBe(true);
    expect(server.calls.refresh).toBe(1);
    expect(store.value).toEqual({ access_token: "access-2", refresh_token: "refresh-2" });
  });

  it("logs out when the refresh token is definitively rejected", async () => {
    const server = fakeServer({ refreshStatus: 401 });
    const client = new ApiClient(memoryStore({ access_token: "expired", refresh_token: "r" }), server.fetchFn);
    const onLogout = vi.fn();
    client.onLogout = onLogout;
    await expect(client.get("/api/x")).rejects.toBeInstanceOf(ApiError);
    expect(onLogout).toHaveBeenCalledOnce();
    expect(client.loggedIn).toBe(false);
  });

  it("keeps the session when the refresh fails for a temporary reason", async () => {
    const server = fakeServer({ refreshStatus: 503 });
    const client = new ApiClient(memoryStore({ access_token: "expired", refresh_token: "r" }), server.fetchFn);
    await expect(client.get("/api/x")).rejects.toMatchObject({ status: 401 });
    expect(client.loggedIn).toBe(true);
  });

  it("reports network failures and server error codes", async () => {
    const down = new ApiClient(memoryStore(null), (async () => { throw new TypeError("offline"); }) as typeof fetch);
    await expect(down.get("/api/x")).rejects.toMatchObject({ code: "NETWORK", status: 0 });
    const bad = new ApiClient(memoryStore(null), (async () => json(409, { error: "NOT_ENOUGH_MONEY", message: "needs more" })) as typeof fetch);
    await expect(bad.post("/api/x")).rejects.toMatchObject({ code: "NOT_ENOUGH_MONEY", message: "needs more" });
  });
});
