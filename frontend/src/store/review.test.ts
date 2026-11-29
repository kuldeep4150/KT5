/* Regression tests from the Phase H review. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiClient, ApiError, type Tokens, type TokenStore } from "../api/client";
import type { Spec } from "../api/types";
import { exactVolume } from "../lib/num";
import { useJournal } from "./journal";
import { useMarket } from "./market";
import { useTrading } from "./trading";

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const later = <T>(ms: number, v: T) => new Promise<T>((r) => setTimeout(() => r(v), ms));

describe("session", () => {
  it("a refresh that finishes after sign-out must not sign the user back in", async () => {
    const store: TokenStore & { value: Tokens | null } = {
      value: { access_token: "old", refresh_token: "r1" },
      load() { return this.value; },
      save(t) { this.value = t; },
    };
    const calls: string[] = [];
    const client = new ApiClient(store, (async (url: string, init?: RequestInit) => {
      calls.push(`${url} ${init?.body ?? ""}`);
      if (url.endsWith("/refresh")) return later(30, json(200, { access_token: "new", refresh_token: "r2" }));
      return new Response(null, { status: 204 });
    }) as typeof fetch);
    const pending = client.refresh();
    await client.logout();
    expect(await pending).toBe(false);
    expect(client.loggedIn).toBe(false);
    expect(store.value).toBeNull();
    // and the freshly minted session is revoked on the server, not left alive
    expect(calls.some((c) => c.includes("/logout") && c.includes("r2"))).toBe(true);
  });
});

describe("account polling", () => {
  beforeEach(() => {
    useTrading.getState().reset();
    useJournal.getState().clear();
    vi.restoreAllMocks();
  });

  it("a slow, older response never overwrites a newer one (or re-announces its deals)", async () => {
    const deal = (ticket: number) => ({ ticket, order_ticket: ticket, position_ticket: 1, symbol: "EURUSD", side: "BUY",
      entry: "IN", reason: "CLIENT", volume: "0.10", price: "1.1", slippage_points: null, profit: "0", commission: "0",
      swap: "0", executed_at: "" });
    let round = 0;
    vi.spyOn(api, "get").mockImplementation(((path: string) => {
      const mine = path.endsWith("/state") ? ++round : round;
      const data = path.endsWith("/state") ? { margin_call: false, balance: String(mine) }
        : path.includes("/deals") ? (mine === 1 ? [deal(1)] : [deal(2), deal(1)]) : [];
      return later(mine === 1 ? 40 : 5, data); // round 1 is slow, round 2 overtakes it
    }) as typeof api.get);
    useTrading.setState({ login: 5, dealsLoaded: true, deals: [deal(1)] as never });
    await Promise.all([useTrading.getState().refresh(), useTrading.getState().refresh()]);
    expect(useTrading.getState().state?.balance).toBe("2");
    expect(useTrading.getState().deals.map((d) => d.ticket)).toEqual([2, 1]);
    await useTrading.getState().refresh();
    expect(useJournal.getState().entries.filter((e) => e.source === "Execution")).toHaveLength(1);
  });

  it.each([[502], [503], [504]])("a gateway error %s (outcome unknown) retries with the SAME request id", async (status) => {
    const ids: string[] = [];
    vi.spyOn(api, "get").mockImplementation((() => Promise.resolve([])) as typeof api.get);
    vi.spyOn(api, "post").mockImplementation(((_p: string, body: { client_request_id: string }) => {
      ids.push(body.client_request_id);
      if (ids.length === 1) return Promise.reject(new ApiError(status, `HTTP_${status}`, "bad gateway"));
      return Promise.resolve({ order_ticket: 1, state: "FILLED", price: "1.1", slippage_points: null });
    }) as typeof api.post);
    useTrading.setState({ login: 5 });
    expect(await useTrading.getState().place({ symbol: "EURUSD", type: "BUY", volume: "0.10" })).toBe(true);
    expect(ids).toHaveLength(2);
    expect(ids[0]).toBe(ids[1]);
  });

  it("says the outcome is unknown when the retry fails too", async () => {
    vi.spyOn(api, "get").mockImplementation((() => Promise.resolve([])) as typeof api.get);
    vi.spyOn(api, "post").mockImplementation((() => Promise.reject(new ApiError(0, "NETWORK", "down"))) as typeof api.post);
    useTrading.setState({ login: 5 });
    await useTrading.getState().place({ symbol: "EURUSD", type: "BUY", volume: "0.10" });
    expect(useJournal.getState().entries.find((e) => e.level === "error")?.message).toMatch(/outcome unknown/i);
  });
});

describe("one-click volume", () => {
  const spec = { volume_min: "0.01", volume_max: "100", volume_step: "0.01" };
  it.each(["500", "0.015", "", "abc", "0", "-1"])("never silently changes %j into another size", (v) => {
    expect(exactVolume(v, spec)).toBeNull();
  });
  it("accepts exactly what was typed", () => {
    expect(exactVolume("0.1", spec)).toBe("0.10");
    expect(exactVolume("100", spec)).toBe("100.00");
  });
});

describe("symbols per account group", () => {
  it("a symbol hidden for one account comes back for the next", () => {
    const spec = (symbol: string) => ({ symbol }) as Spec;
    useMarket.getState().setSpecs([spec("EURUSD"), spec("GBPUSD"), spec("XAUUSD")]);
    useMarket.getState().setTradable(["EURUSD"]); // CENT group
    expect(useMarket.getState().symbols).toEqual(["EURUSD"]);
    useMarket.getState().setTradable(["XAUUSD", "GBPUSD", "EURUSD"]); // back to STANDARD
    expect(useMarket.getState().symbols).toEqual(["EURUSD", "GBPUSD", "XAUUSD"]);
  });
});
