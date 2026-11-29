import { create } from "zustand";
import type { Quote, Spec } from "../api/types";
import { D } from "../lib/num";

export type Dir = -1 | 0 | 1;
export interface LiveQuote extends Quote { bidDir: Dir; askDir: Dir; seq: number }
export type FeedStatus = "connecting" | "online" | "offline";

interface MarketState {
  specs: Record<string, Spec>;
  symbols: string[];
  quotes: Record<string, LiveQuote>;
  selected: string;
  feed: FeedStatus;
  pingMs: number | null;
  setSpecs(s: Spec[]): void;
  applyQuotes(q: Quote[]): void;
  /** Account switch: show exactly the symbols the account's group can trade. */
  setTradable(s: string[]): void;
  select(symbol: string): void;
  setFeed(f: FeedStatus): void;
  setPing(ms: number | null): void;
}

const dir = (prev: string | undefined, next: string, keep: Dir): Dir =>
  prev === undefined ? 0 : D(next).gt(prev) ? 1 : D(next).lt(prev) ? -1 : keep;

export const useMarket = create<MarketState>((set) => ({
  specs: {},
  symbols: [],
  quotes: {},
  selected: "EURUSD",
  feed: "connecting",
  pingMs: null,
  setSpecs: (list) =>
    set((st) => ({
      specs: Object.fromEntries(list.map((s) => [s.symbol, s])),
      symbols: list.map((s) => s.symbol),
      selected: list.some((s) => s.symbol === st.selected) ? st.selected : (list[0]?.symbol ?? ""),
    })),
  applyQuotes: (list) =>
    set((st) => {
      const quotes = { ...st.quotes };
      for (const q of list) {
        const p = quotes[q.s];
        quotes[q.s] = {
          ...q,
          bidDir: dir(p?.b, q.b, p?.bidDir ?? 0),
          askDir: dir(p?.a, q.a, p?.askDir ?? 0),
          seq: (p?.seq ?? 0) + 1,
        };
      }
      return { quotes };
    }),
  setTradable: (list) =>
    set((st) => {
      // always filter the FULL spec list, so a symbol hidden for one account returns for the next
      const symbols = Object.keys(st.specs).filter((s) => list.includes(s));
      return {
        symbols,
        selected: symbols.includes(st.selected) ? st.selected : (symbols[0] ?? ""),
        quotes: Object.fromEntries(Object.entries(st.quotes).filter(([k]) => symbols.includes(k))),
      };
    }),
  select: (selected) => set({ selected }),
  // when the feed is down the prices on screen are old: say so on every symbol
  setFeed: (feed) =>
    set((st) =>
      feed === "online"
        ? { feed }
        : {
            feed,
            pingMs: null,
            quotes: Object.fromEntries(Object.entries(st.quotes).map(([k, q]) => [k, { ...q, st: "STALE" as const }])),
          },
    ),
  setPing: (pingMs) => set({ pingMs }),
}));
