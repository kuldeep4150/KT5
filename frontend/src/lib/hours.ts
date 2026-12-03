/* Is this market shut right now? A schedule, not a live fact: it does not know about holidays, so on a holiday
 * the symbol still shows its usual "stale" tag. Times are the usual trading hours of each market. */
import type { Spec } from "../api/types";

const IST_MIN = 330; // India is UTC+5:30 all year

export function closedNow(spec: Spec | undefined, nowMs: number): boolean {
  if (!spec) return false;
  if (spec.profit_currency === "INR") {
    const ist = new Date(nowMs + IST_MIN * 60_000);
    const day = ist.getUTCDay(); // 0 Sunday … 6 Saturday, counted in Indian time
    const minute = ist.getUTCHours() * 60 + ist.getUTCMinutes();
    if (day === 0 || day === 6) return true;
    const commodity = spec.asset_class === "METAL" || spec.asset_class === "COMMODITY"; // MCX: 9:00 to 23:30
    const [open, close] = commodity ? [9 * 60, 23 * 60 + 30] : [9 * 60 + 15, 15 * 60 + 30]; // NSE: 9:15 to 15:30
    return minute < open || minute >= close;
  }
  if (spec.asset_class === "CRYPTO") return false;
  const d = new Date(nowMs);
  const day = d.getUTCDay();
  const hour = d.getUTCHours();
  // forex, gold and index CFDs: shut from Friday 22:00 to Sunday 22:00 UTC
  return day === 6 || (day === 5 && hour >= 22) || (day === 0 && hour < 22);
}
