import { create } from "zustand";
import { usePrefs } from "./prefs";

export type Page = "dashboard" | "trade" | "orders" | "portfolio" | "funds" | "reports" | "alerts" | "profile";

interface UiState {
  page: Page; // the terminal screen chosen in the top menu
  orderSymbol: string | null; // order window open for this symbol
  orderSide: "BUY" | "SELL"; // the side the order window starts on
  editTicket: number | null; // position modify / partial-close dialog
  editOrder: number | null; // pending order modify dialog
  oneClick: boolean;
  askOneClick: boolean;
  lots: string;
  view: "terminal" | "admin";
  security: boolean; // two-step sign-in window
  openSecurity(open: boolean): void;
  alertSymbol: string | null; // new price alert window open for this symbol
  openAlert(symbol: string | null): void;
  setView(v: "terminal" | "admin"): void;
  openOrder(symbol: string | null, side?: "BUY" | "SELL"): void;
  setPage(page: Page): void;
  editPosition(ticket: number | null): void;
  editPending(ticket: number | null): void;
  setOneClick(on: boolean): void;
  setAskOneClick(v: boolean): void;
  setLots(v: string): void;
  reset(): void;
}

// one-click is off on every load and sign-out: trading without confirmation is an explicit choice
const initial = () => ({ page: usePrefs.getState().start as Page, orderSide: "BUY" as "BUY" | "SELL", orderSymbol: null, editTicket: null, editOrder: null, oneClick: false, askOneClick: false, lots: usePrefs.getState().lots, view: "terminal" as "terminal" | "admin", security: false, alertSymbol: null as string | null });

export const useUi = create<UiState>((set) => ({
  ...initial(),
  setView: (view) => set({ view }),
  openSecurity: (security) => set({ security }),
  openAlert: (alertSymbol) => set({ alertSymbol }),
  // without a side (symbol switched inside the window) the chosen side is kept
  openOrder: (orderSymbol, side) => set(side ? { orderSymbol, orderSide: side } : { orderSymbol }),
  setPage: (page) => set({ page }),
  editPosition: (editTicket) => set({ editTicket }),
  editPending: (editOrder) => set({ editOrder }),
  setOneClick: (oneClick) => set({ oneClick, askOneClick: false }),
  setAskOneClick: (askOneClick) => set({ askOneClick }),
  setLots: (lots) => set({ lots }),
  reset: () => set(initial()),
}));
