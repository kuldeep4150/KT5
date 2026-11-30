import { create } from "zustand";
import { api } from "../api/client";
import type { Bar } from "../api/types";
import { cleanLists, previousClose, toggle, type Lists } from "../lib/watch";

const KEY = "kt5.watchlists"; // kept in this browser only

function stored(): { lists: Lists; active: number } {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? "null");
    return { lists: cleanLists(v?.lists), active: [0, 1, 2, 3].includes(v?.active) ? v.active : 0 };
  } catch {
    return { lists: cleanLists(null), active: 0 };
  }
}

function save(lists: Lists, active: number) {
  try {
    localStorage.setItem(KEY, JSON.stringify({ lists, active }));
  } catch {
    /* not remembered */
  }
}

interface WatchState {
  lists: Lists;
  active: number; // 0 = All, 1-3 = personal lists
  closes: Record<string, string | null>; // previous day's close per symbol
  show(active: number): void;
  toggle(list: number, symbol: string): void;
  loadCloses(symbols: string[]): Promise<void>;
}

export const useWatch = create<WatchState>((set, get) => ({
  ...stored(),
  closes: {},
  show(active) {
    set({ active });
    save(get().lists, active);
  },
  toggle(list, symbol) {
    const lists = toggle(get().lists, list - 1, symbol);
    set({ lists });
    save(lists, get().active);
  },
  async loadCloses(symbols) {
    // one at a time: this is background decoration and must not compete with trading requests
    for (const s of symbols) {
      try {
        const r = await api.get<{ bars: Bar[] }>(`/api/v1/market/bars?symbol=${encodeURIComponent(s)}&tf=D1&limit=3`);
        set((st) => ({ closes: { ...st.closes, [s]: previousClose(r.bars, Date.now()) } }));
      } catch {
        /* the change is simply not shown; the next round retries */
      }
    }
  },
}));
