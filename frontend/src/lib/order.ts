/* Order window helpers (display only). */
import { D, isNum } from "./num";

/** Units of the base currency behind a volume. A cent account's lot is 1/100 of a standard lot. */
export function lotUnits(lots: string, contractSize: string, cent: boolean): string | null {
  if (!isNum(lots) || D(lots).lte(0)) return null;
  const units = D(lots).times(contractSize);
  return (cent ? units.div(100) : units).toString();
}
