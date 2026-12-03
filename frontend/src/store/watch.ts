import { create } from "zustand";
import { api } from "../api/client";
import type { Bar } from "../api/types";
import { add, clear, cleanLists, cleanMain, cleanSymbols, move, previousClose, relocate, remove, type Lists, type Main, type Watchlists } from "../lib/watch";

const KEY = "kt5.watchlists"; // kept in this browser only

function stored(): Watchlists & { active: number; dashHidden: string[] } {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? "null");
    return { main: cleanMain(v?.main), lists: cleanLists(v?.lists), active: [0, 1, 2, 3].includes(v?.active) ? v.active : 0,
      dashHidden: cleanSymbols(v?.dashHidden) };
  } catch {
    return { main: cleanMain(null), lists: cleanLists(null), active: 0, dashHidden: [] };
  }
}

function save({ main, lists, active, dashHidden }: Watchlists & { active: number; dashHidden: string[] }) {
  try {
    localStorage.setItem(KEY, JSON.stringify({ main, lists, active, dashHidden }));
  } catch {
    /* not remembered */
  }
}

interface WatchState {
  main: Main; // changes to the first list
  lists: Lists;
  active: number; // 0 = the first list, 1-3 = personal lists
  closes: Record<string, string | null>; // previous day's close per symbol
  dashHidden: string[]; // symbols the user removed from the Dashboard (new symbols appear by themselves)
  setDashboard(symbol: string, shown: boolean): void;
  resetDashboard(): void;
  show(active: number): void;
  add(list: number, symbol: string): void;
  remove(list: number, symbol: string): void;
  toggle(list: number, symbol: string): void;
  move(tradable: string[], list: number, symbol: string, by: -1 | 1): void;
  relocate(tradable: string[], list: number, symbol: string, target: string): void;
  clear(tradable: string[], list: number): void; // empty the list
  restore(): void; // bring every symbol back to the first list, in the standard order
  loadCloses(symbols: string[]): Promise<void>;
}

export const useWatch = create<WatchState>((set, get) => {
  const apply = (change: (w: Watchlists) => Watchlists) => {
    const { main, lists } = change({ main: get().main, lists: get().lists });
    set({ main, lists });
    save(get());
  };
  return {
    ...stored(),
    closes: {},
    show(active) {
      set({ active });
      save(get());
    },
    add: (list, symbol) => apply((w) => add(w, list, symbol)),
    remove: (list, symbol) => apply((w) => remove(w, list, symbol)),
    toggle: (list, symbol) =>
      apply((w) => (list > 0 && w.lists[list - 1].includes(symbol) ? remove(w, list, symbol) : add(w, list, symbol))),
    move: (tradable, list, symbol, by) => apply((w) => move(tradable, w, list, symbol, by)),
    relocate: (tradable, list, symbol, target) => apply((w) => relocate(tradable, w, list, symbol, target)),
    clear: (tradable, list) => apply((w) => clear(tradable, w, list)),
    restore: () => apply((w) => ({ ...w, main: cleanMain(null) })),
    setDashboard(symbol, shown) {
      const rest = get().dashHidden.filter((s) => s !== symbol);
      set({ dashHidden: shown ? rest : [...rest, symbol] });
      save(get());
    },
    resetDashboard() {
      set({ dashHidden: [] });
      save(get());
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
  };
});
