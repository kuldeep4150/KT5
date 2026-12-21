import { create } from "zustand";
import { api, ApiError } from "../api/client";
import type { Account, AccountState, Deal, ExecResult, Order, OrderBody, Position } from "../api/types";
import { cashText } from "../lib/currency";
import { newRequestId } from "../lib/num";
import { useCurrency } from "./currency";
import { journal } from "./journal";
import { useTradeError } from "./tradeError";

interface TradingState {
  accounts: Account[];
  accountsLoaded: boolean; // the list came back from the server at least once
  accountError: string | null; // why opening an account failed
  login: number | null;
  state: AccountState | null;
  positions: Position[];
  orders: Order[];
  deals: Deal[];
  dealsLoaded: boolean;
  online: boolean;
  busy: Record<string, boolean>;
  loadAccounts(): Promise<void>;
  openAccount(type: "STANDARD" | "CENT"): Promise<void>;
  switchAccount(login: number): void;
  refresh(): Promise<void>;
  place(body: OrderBody): Promise<boolean>;
  close(p: Position, volume?: string): Promise<boolean>;
  modifyPosition(ticket: number, sl: string | null, tp: string | null): Promise<boolean>;
  modifyOrder(ticket: number, price: string, sl: string | null, tp: string | null): Promise<boolean>;
  cancelOrder(ticket: number): Promise<boolean>;
  reset(): void;
}

const empty = { state: null, positions: [], orders: [], deals: [], dealsLoaded: false };
const base = (login: number) => `/api/v1/accounts/${login}`;
const why = (e: unknown) => (e instanceof ApiError ? `${e.code}: ${e.message}` : String(e));

/** A profit for the journal, in rupees when the viewer chose that. */
function profitText(value: string | null): string {
  const s = useTrading.getState();
  const { inr } = useCurrency.getState();
  return cashText(value, s.state?.currency ?? s.accounts.find((a) => a.login === s.login)?.currency, inr) + (inr ? " INR" : "");
}

const describeDeal = (d: Deal) =>
  `deal #${d.ticket} ${d.entry === "IN" ? "open" : "close"} ${d.side} ${d.volume} ${d.symbol} at ${d.price}` +
  ` (position #${d.position_ticket}${d.reason === "CLIENT" ? "" : `, ${d.reason.replace("_", "-")}`})` +
  (d.entry === "OUT" ? ` profit ${profitText(d.profit)}` : "");

/** The request may or may not have reached the engine. */
const outcomeUnknown = (e: unknown) => e instanceof ApiError && [0, 502, 503, 504].includes(e.status);

export const useTrading = create<TradingState>((set, get) => {
  // responses can overtake each other (the poll and a post-trade refresh): only newer ones apply
  let issued = 0;
  let applied = 0;

  /** Run a trade action once at a time per key; journal the outcome; always resync. */
  async function act<T>(key: string, what: string, fn: (login: number) => Promise<T>, done: (r: T) => string) {
    const login = get().login;
    if (login === null || get().busy[key]) return false;
    set((s) => ({ busy: { ...s.busy, [key]: true } }));
    journal("info", "Trade", `${what} requested`);
    try {
      journal("ok", "Trade", done(await fn(login)));
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.code === "TOO_SOON")
        useTradeError.getState().show("Can't exit yet", e.message);
      journal("error", "Trade", outcomeUnknown(e)
        ? `${what}: OUTCOME UNKNOWN (${why(e)}). Check positions and orders before sending it again.`
        : `${what} failed - ${why(e)}`);
      return false;
    } finally {
      await get().refresh();
      set((s) => ({ busy: { ...s.busy, [key]: false } }));
    }
  }

  /** If the outcome is unknown (network or gateway error), re-send once with the SAME
   *  client_request_id: the server replays the original result, so a trade can't be doubled. */
  async function idempotent<T>(send: () => Promise<T>): Promise<T> {
    try {
      return await send();
    } catch (e) {
      if (!outcomeUnknown(e)) throw e;
      journal("warn", "Trade", "connection problem, retrying with the same request id");
      await new Promise((r) => setTimeout(r, 800));
      return send();
    }
  }

  return {
    accounts: [],
    accountsLoaded: false,
    accountError: null,
    login: null,
    ...empty,
    online: true,
    busy: {},

    async loadAccounts() {
      const accounts = await api.get<Account[]>("/api/v1/accounts");
      set({ accounts, accountsLoaded: true });
      const current = get().login;
      if (!accounts.some((a) => a.login === current) && accounts.length) get().switchAccount(accounts[0].login);
    },

    async openAccount(type) {
      set({ accountError: null });
      try {
        const a = await api.post<Account>("/api/v1/accounts", { account_type: type });
        journal("ok", "Account", `opened ${type} account ${a.login}`);
        await get().loadAccounts();
        get().switchAccount(a.login);
      } catch (e) {
        journal("error", "Account", why(e));
        set({ accountError: why(e) });
      }
    },

    switchAccount(login) {
      if (login === get().login) return;
      set({ login, ...empty });
      journal("info", "Account", `switched to account ${login}`);
      void get().refresh();
    },

    async refresh() {
      const login = get().login;
      if (login === null) return;
      const seq = ++issued;
      try {
        const [state, positions, orders, deals] = await Promise.all([
          api.get<AccountState>(`${base(login)}/state`),
          api.get<Position[]>(`${base(login)}/positions`),
          api.get<Order[]>(`${base(login)}/orders?active=true`),
          api.get<Deal[]>(`${base(login)}/deals?limit=200`),
        ]);
        if (get().login !== login || seq < applied) return; // switched, or overtaken by a newer one
        applied = seq;
        const prev = get();
        // anything the server executed (including SL/TP and stop-out) shows up as a new deal
        if (prev.dealsLoaded) {
          const known = new Set(prev.deals.map((d) => d.ticket));
          deals.filter((d) => !known.has(d.ticket)).reverse().forEach((d) =>
            journal(d.reason === "STOP_OUT" ? "warn" : "ok", "Execution", describeDeal(d)));
        }
        if (state.margin_call && !prev.state?.margin_call)
          journal("warn", "Risk", `MARGIN CALL: margin level ${state.margin_level}% on account ${login}`);
        if (!state.margin_call && prev.state?.margin_call) journal("info", "Risk", "margin call cleared");
        if (!prev.online) journal("ok", "Network", "server connection restored");
        set({ state, positions, orders, deals, dealsLoaded: true, online: true });
      } catch (e) {
        if (get().login !== login || seq < applied) return;
        applied = seq;
        if (get().online) journal("error", "Network", `account update failed - ${why(e)}`);
        set({ online: false });
      }
    },

    place(body) {
      const withId = { ...body, client_request_id: newRequestId() };
      const label = `${body.type.replace("_", " ")} ${body.volume} ${body.symbol}`;
      return act("order", label,
        (login) => idempotent(() => api.post<ExecResult>(`${base(login)}/orders`, withId)),
        (r) => r.state === "PLACED"
          ? `order #${r.order_ticket} placed: ${label} at ${r.price}`
          : `order #${r.order_ticket} filled: ${label} at ${r.price}` +
            (r.slippage_points && Number(r.slippage_points) !== 0 ? ` (slippage ${r.slippage_points} pts)` : ""));
    },

    close(p, volume) {
      const id = newRequestId();
      return act(`pos:${p.ticket}`, `close #${p.ticket} ${volume ?? p.volume} ${p.symbol}`,
        (login) => idempotent(() => api.post<ExecResult>(`${base(login)}/positions/${p.ticket}/close`,
          { volume, client_request_id: id })),
        (r) => `closed #${p.ticket} ${r.volume} ${p.symbol} at ${r.price}, profit ${profitText(r.profit)}`);
    },

    modifyPosition(ticket, sl, tp) {
      return act(`pos:${ticket}`, `modify #${ticket}`,
        (login) => api.patch<Position>(`${base(login)}/positions/${ticket}`, { sl, tp }),
        (p) => `position #${ticket} modified: SL ${p.sl ?? "none"}, TP ${p.tp ?? "none"}`);
    },

    modifyOrder(ticket, price, sl, tp) {
      return act(`ord:${ticket}`, `modify order #${ticket}`,
        (login) => api.patch<Order>(`${base(login)}/orders/${ticket}`, { price, sl, tp }),
        (o) => `order #${ticket} modified: price ${o.price_trigger}`);
    },

    cancelOrder(ticket) {
      return act(`ord:${ticket}`, `cancel order #${ticket}`,
        (login) => api.del<Order>(`${base(login)}/orders/${ticket}`),
        () => `order #${ticket} cancelled`);
    },

    reset: () => set({ accounts: [], accountsLoaded: false, accountError: null, login: null, ...empty, online: true, busy: {} }),
  };
});
