/* Notifications and price alerts of the signed-in user. */
import { create } from "zustand";
import { api, ApiError } from "../api/client";
import type { Notice, PriceAlert } from "../api/types";
import { journal } from "./journal";

const seenKey = (user: string) => `kt5.seen.${user}`; // "read up to here", kept in this browser

function readSeen(user: string): number {
  try {
    return Number(localStorage.getItem(seenKey(user))) || 0;
  } catch {
    return 0;
  }
}

interface NoticeState {
  user: string | null;
  items: Notice[]; // newest first
  loaded: boolean;
  seen: number; // epoch ms: anything later is unread
  toasts: Notice[];
  alerts: PriceAlert[] | null; // null until first loaded
  error: string;
  start(user: string): void;
  refresh(): Promise<void>;
  refreshAlerts(): Promise<void>;
  addAlert(body: { symbol: string; price: string; note?: string; login?: number }): Promise<string | null>;
  removeAlert(id: number): Promise<void>;
  markRead(): void;
  dismiss(id: string): void;
  reset(): void;
}

const why = (e: unknown) => (e instanceof ApiError ? e.message : String(e));
const empty = { user: null, items: [], loaded: false, seen: 0, toasts: [], alerts: null, error: "" };

export const useNotices = create<NoticeState>((set, get) => {
  let session = 0; // answers that arrive after a sign-out are dropped
  let busy = false;

  return {
    ...empty,

    start(user) {
      if (get().user === user) return;
      session++;
      busy = false;
      set({ ...empty, user, seen: readSeen(user) });
    },

    async refresh() {
      if (busy || get().user === null) return;
      busy = true;
      const mine = session;
      try {
        const items = await api.get<Notice[]>("/api/v1/notifications");
        if (mine !== session) return;
        const prev = get();
        const known = new Set(prev.items.map((n) => n.id));
        // the first load is history; only what appears afterwards is announced
        const fresh = prev.loaded ? items.filter((n) => !known.has(n.id)) : [];
        for (const n of [...fresh].reverse()) journal(n.kind === "RISK" ? "warn" : "info", "Notice", `${n.title}. ${n.text}`);
        set({ items, loaded: true, error: "", toasts: [...fresh, ...prev.toasts].slice(0, 3) });
        if (fresh.some((n) => n.kind === "ALERT") && prev.alerts) await get().refreshAlerts();
      } catch (e) {
        if (mine === session) set({ error: why(e) });
      } finally {
        if (mine === session) busy = false;
      }
    },

    async refreshAlerts() {
      const mine = session;
      try {
        const alerts = await api.get<PriceAlert[]>("/api/v1/alerts");
        if (mine === session) set({ alerts, error: "" });
      } catch (e) {
        if (mine === session) set({ error: why(e) });
      }
    },

    /** Returns what went wrong, or null when the alert was created. */
    async addAlert(body) {
      try {
        const a = await api.post<PriceAlert>("/api/v1/alerts", body);
        journal("ok", "Alert", `alert set: ${a.symbol} ${a.direction === "ABOVE" ? "rises to" : "falls to"} ${a.price}`);
        await get().refreshAlerts();
        return null;
      } catch (e) {
        return why(e);
      }
    },

    async removeAlert(id) {
      try {
        await api.del(`/api/v1/alerts/${id}`);
      } catch (e) {
        journal("error", "Alert", why(e));
      }
      await get().refreshAlerts();
    },

    markRead() {
      const { user, items, seen } = get();
      const newest = items.length ? Date.parse(items[0].at) : 0; // the server's clock, not this one
      if (user === null || newest <= seen) return;
      try {
        localStorage.setItem(seenKey(user), String(newest));
      } catch {
        /* not remembered */
      }
      set({ seen: newest });
    },

    dismiss: (id) => set((s) => ({ toasts: s.toasts.filter((n) => n.id !== id) })),

    reset() {
      session++;
      busy = false;
      set(empty);
    },
  };
});

export const unreadCount = (items: Notice[], seen: number) => items.filter((n) => Date.parse(n.at) > seen).length;
