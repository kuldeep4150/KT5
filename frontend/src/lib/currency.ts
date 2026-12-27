/* Showing an account's money in rupees. This changes only what is on screen: the account, its
 * ledger and the main wallet stay in dollars. The rate is fixed. */
import { D, money } from "./num";

export const INR_PER_USD = 100;

/** `value` (in the account's currency, USD or USC) as it should be shown. */
export function shown(value: string | null | undefined, currency: string | undefined, inr: boolean) {
  if (!inr || value === null || value === undefined || !currency) return value;
  // a Cent account is in US cents: 100 USC are 1 USD, so 1 USC is worth 1 rupee
  const rate = currency === "USC" ? INR_PER_USD / 100 : INR_PER_USD;
  return D(value).times(rate).toFixed(2);
}

export const unit = (currency: string | undefined, inr: boolean) => (inr && currency ? "INR" : currency ?? "");

/** The same, formatted for reading. */
export const cashText = (value: string | null | undefined, currency: string | undefined, inr: boolean) =>
  money(shown(value, currency, inr));

/** Server messages say "profit 8.00 USD": say it in rupees too. */
export function inRupees(text: string, inr: boolean): string {
  return inr ? text.replace(/profit (-?\d+(?:\.\d+)?) (USD|USC)\b/g, (_, v: string, c: string) => `profit ${shown(v, c, true)} INR`) : text;
}

/** A wallet amount in dollars (USDT) shown as rupees, for reading. */
export const rupees = (usd: string | null | undefined) => (usd === null || usd === undefined ? "—" : money(D(usd).times(INR_PER_USD).toFixed(2)));
