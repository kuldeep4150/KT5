import { create } from "zustand";

interface UiState {
  orderSymbol: string | null; // order window open for this symbol
  editTicket: number | null; // position modify / partial-close dialog
  editOrder: number | null; // pending order modify dialog
  oneClick: boolean;
  askOneClick: boolean;
  lots: string;
  view: "terminal" | "admin";
  setView(v: "terminal" | "admin"): void;
  openOrder(symbol: string | null): void;
  editPosition(ticket: number | null): void;
  editPending(ticket: number | null): void;
  setOneClick(on: boolean): void;
  setAskOneClick(v: boolean): void;
  setLots(v: string): void;
  reset(): void;
}

// one-click is off on every load and sign-out: trading without confirmation is an explicit choice
const initial = { orderSymbol: null, editTicket: null, editOrder: null, oneClick: false, askOneClick: false, lots: "0.10", view: "terminal" as "terminal" | "admin" };

export const useUi = create<UiState>((set) => ({
  ...initial,
  setView: (view) => set({ view }),
  openOrder: (orderSymbol) => set({ orderSymbol }),
  editPosition: (editTicket) => set({ editTicket }),
  editPending: (editOrder) => set({ editOrder }),
  setOneClick: (oneClick) => set({ oneClick, askOneClick: false }),
  setAskOneClick: (askOneClick) => set({ askOneClick }),
  setLots: (lots) => set({ lots }),
  reset: () => set(initial),
}));
