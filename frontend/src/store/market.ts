import { create } from "zustand";
import type { Quote, Spec } from "../api/types";
import { D } from "../lib/num";

export type Dir = -1 | 0 | 1;
export interface LiveQuote extends Quote { bidDir: Dir; askDir: Dir; seq: number }
export type FeedStatus = "connecting" | "online" | "offline";
/** Two separate markets: Indian instruments (quoted in rupees) and Forex (everything else: pairs, metals, crypto). */
export type Segment = "forex" | "indian";
export const SEGMENTS: [Segment, string][] = [["forex", "Forex"], ["indian", "Indian Market"]];
export const isIndian = (spec: Spec | undefined) => spec?.profit_currency === "INR";

const SEGMENT_KEY = "kt5.segment"; // kept in this browser only
function storedSegment(): Segment {
  try {
    return localStorage.getItem(SEGMENT_KEY) === "indian" ? "indian" : "forex";
  } catch {
    return "forex";
  }
}

interface MarketState {
  specs: Record<string, Spec>;
  symbols: string[]; // what the chosen market shows: the account's symbols, in the chosen segment
  allowed: string[]; // every symbol the account may trade, both segments
  segment: Segment;
  setSegment(segment: Segment): void;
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

const inSegment = (specs: Record<string, Spec>, allowed: string[], segment: Segment) =>
  allowed.filter((s) => isIndian(specs[s]) === (segment === "indian"));

export const useMarket = create<MarketState>((set) => ({
  specs: {},
  symbols: [],
  allowed: [],
  segment: storedSegment(),
  setSegment: (segment) =>
    set((st) => {
      try {
        localStorage.setItem(SEGMENT_KEY, segment);
      } catch {
        /* not remembered */
      }
      const symbols = inSegment(st.specs, st.allowed, segment);
      return { segment, symbols, selected: symbols.includes(st.selected) ? st.selected : (symbols[0] ?? "") };
    }),
  quotes: {},
  selected: "EURUSD",
  feed: "connecting",
  pingMs: null,
  setSpecs: (list) =>
    set((st) => {
      const specs = Object.fromEntries(list.map((s) => [s.symbol, s]));
      const allowed = list.map((s) => s.symbol);
      const symbols = inSegment(specs, allowed, st.segment);
      return { specs, allowed, symbols, selected: symbols.includes(st.selected) ? st.selected : (symbols[0] ?? "") };
    }),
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
      const allowed = Object.keys(st.specs).filter((s) => list.includes(s));
      const symbols = inSegment(st.specs, allowed, st.segment);
      return {
        allowed,
        symbols,
        selected: symbols.includes(st.selected) ? st.selected : (symbols[0] ?? ""),
        quotes: Object.fromEntries(Object.entries(st.quotes).filter(([k]) => allowed.includes(k))),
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
