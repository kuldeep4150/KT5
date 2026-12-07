import { create } from "zustand";

/** A refused trade action the client must see (for example closing before the minimum hold time). */
interface TradeErrorState {
  title: string | null;
  text: string | null;
  show(title: string, text: string): void;
  clear(): void;
}

export const useTradeError = create<TradeErrorState>((set) => ({
  title: null,
  text: null,
  show: (title, text) => set({ title, text }),
  clear: () => set({ title: null, text: null }),
}));
