/* The viewer's choice of how account money is shown, kept in this browser only. */
import { create } from "zustand";
import { cashText, unit } from "../lib/currency";
import { useTrading } from "./trading";

const KEY = "kt5.currency";

function stored(): boolean {
  try {
    return localStorage.getItem(KEY) === "INR";
  } catch {
    return false;
  }
}

export const useCurrency = create<{ inr: boolean; setInr(inr: boolean): void }>((set) => ({
  inr: stored(),
  setInr(inr) {
    try {
      localStorage.setItem(KEY, inr ? "INR" : "ACCOUNT");
    } catch {
      /* not remembered */
    }
    set({ inr });
  },
}));

const inUse = (s: ReturnType<typeof useTrading.getState>) =>
  s.state?.currency ?? s.accounts.find((a) => a.login === s.login)?.currency;

/** Money of the account in use, as chosen: `text(value)` and the `unit` to write after it. */
export function useCash() {
  const inr = useCurrency((s) => s.inr);
  const currency = useTrading(inUse);
  return { inr, unit: unit(currency, inr), text: (v: string | null | undefined) => cashText(v, currency, inr) };
}
