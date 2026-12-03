/* How account money is shown follows the market chosen: Forex shows the account's own
   currency (USD), Indian Market shows rupees (display only: 1 USD = 100 INR). */
import { create } from "zustand";
import { cashText, unit } from "../lib/currency";
import { useMarket } from "./market";
import { useTrading } from "./trading";

export const useCurrency = create<{ inr: boolean }>(() => ({ inr: useMarket.getState().segment === "indian" }));
useMarket.subscribe((m) => {
  const inr = m.segment === "indian";
  if (useCurrency.getState().inr !== inr) useCurrency.setState({ inr });
});

const inUse = (s: ReturnType<typeof useTrading.getState>) =>
  s.state?.currency ?? s.accounts.find((a) => a.login === s.login)?.currency;

/** Money of the account in use, as chosen: `text(value)` and the `unit` to write after it. */
export function useCash() {
  const inr = useCurrency((s) => s.inr);
  const currency = useTrading(inUse);
  return { inr, unit: unit(currency, inr), text: (v: string | null | undefined) => cashText(v, currency, inr) };
}
