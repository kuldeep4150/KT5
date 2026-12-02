/* Figures for the phone History screen. Money is summed with Decimal, never floats. */
import type { LedgerLine } from "../api/types";
import { D } from "./num";

export interface HistorySummary {
  deposit: string; withdrawal: string; profit: string; swap: string; commission: string;
}

/** Totals of an account's money movements, as the History screen lists them.
 *  Money moved in from the wallet counts as a deposit, money moved out as a withdrawal (a negative figure).
 *  Credit lines are not balance and are left out. */
export function historySummary(lines: LedgerLine[]): HistorySummary {
  let deposit = D(0), withdrawal = D(0), profit = D(0), swap = D(0), commission = D(0);
  for (const l of lines) {
    if (l.ledger !== "BALANCE") continue;
    const amount = D(l.amount);
    if (l.entry_type === "DEPOSIT" || (l.entry_type === "TRANSFER" && amount.gt(0))) deposit = deposit.plus(amount);
    else if (l.entry_type === "WITHDRAWAL" || (l.entry_type === "TRANSFER" && amount.lt(0))) withdrawal = withdrawal.plus(amount);
    else if (l.entry_type === "TRADE_PNL") profit = profit.plus(amount);
    else if (l.entry_type === "SWAP") swap = swap.plus(amount);
    else if (l.entry_type === "COMMISSION") commission = commission.plus(amount);
  }
  const f = (v: ReturnType<typeof D>) => v.toFixed(2);
  return { deposit: f(deposit), withdrawal: f(withdrawal), profit: f(profit), swap: f(swap), commission: f(commission) };
}

export type HistoryPeriod = "today" | "week" | "month" | "all";
export const HISTORY_PERIODS: [HistoryPeriod, string][] = [
  ["today", "Today"], ["week", "Last 7 days"], ["month", "Last 30 days"], ["all", "All time"],
];

/** Start of the period as epoch ms (0 = from the beginning), counted in whole UTC days. */
export function periodStart(period: HistoryPeriod, nowMs: number): number {
  const today = Math.floor(nowMs / 86_400_000) * 86_400_000;
  return period === "all" ? 0 : period === "today" ? today : today - (period === "week" ? 6 : 29) * 86_400_000;
}
