/* Main wallet sums (display only: the server decides). */
import { D } from "./num";

/** The USD that can leave an account for the wallet: its own money, never credit or margin in use.
 *  `free` is the free margin when it is known. A Cent account holds 100 USC for each USD. */
export function movableUsd(balance: string, free: string | undefined, cent: boolean): string {
  const own = free !== undefined && D(free).lt(balance) ? D(free) : D(balance);
  if (own.lte(0)) return "0.00";
  return (cent ? own.div(100) : own).toFixed(2, 1); // rounded down
}
