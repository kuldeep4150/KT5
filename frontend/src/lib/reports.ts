/* Report periods, totals and CSV export. Money is summed with Decimal, never floats. */
import type { Deal } from "../api/types";
import { D, isNum } from "./num";

export const PERIODS = [
  ["today", "Today"], ["week", "7 days"], ["half", "15 days"], ["month", "30 days"], ["quarter", "3 months"], ["custom", "Custom"],
] as const;
export type Period = (typeof PERIODS)[number][0];
const DAYS: Record<Exclude<Period, "custom">, number> = { today: 1, week: 7, half: 15, month: 30, quarter: 92 };
const DAY = 86_400_000;

export interface Range { from: number; to: number } // epoch ms, `to` exclusive

/** Whole UTC days, ending with today. Custom dates are "YYYY-MM-DD" and both included;
 *  null while they are missing or the wrong way round. */
export function periodRange(period: Period, nowMs: number, from = "", to = ""): Range | null {
  if (period !== "custom") {
    const end = Math.floor(nowMs / DAY) * DAY + DAY;
    return { from: end - DAYS[period] * DAY, to: end };
  }
  const a = Date.parse(`${from}T00:00:00Z`);
  const b = Date.parse(`${to}T00:00:00Z`);
  return Number.isNaN(a) || Number.isNaN(b) || b < a ? null : { from: a, to: b + DAY };
}

export const within = (iso: string, r: Range) => {
  const t = Date.parse(iso);
  return t >= r.from && t < r.to;
};

/** Read a newest-first history page by page, until it reaches back past `from` or ends. */
export async function collect<T>(page: (offset: number) => Promise<T[]>, at: (row: T) => string, from: number,
                                 size = 500, maxPages = 20): Promise<{ rows: T[]; complete: boolean }> {
  const rows: T[] = [];
  for (let n = 0; n < maxPages; n++) {
    const batch = await page(n * size);
    rows.push(...batch);
    if (batch.length < size || Date.parse(at(batch[batch.length - 1])) < from) return { rows, complete: true };
  }
  return { rows, complete: false };
}

export interface PnlRow {
  key: string; trades: number; lots: string; profit: string; swap: string; commission: string; net: string;
}

/** Group deals by `keyOf` (a day, a symbol). A "trade" is a closing deal; commission counts on every deal. */
export function pnlBy(deals: Deal[], keyOf: (d: Deal) => string): PnlRow[] {
  const groups = new Map<string, Deal[]>();
  for (const d of deals) groups.set(keyOf(d), [...(groups.get(keyOf(d)) ?? []), d]);
  return [...groups].map(([key, list]) => {
    const t = totals(list);
    return { key, trades: t.trades, lots: t.lots, profit: t.profit, swap: t.swap, commission: t.commission, net: t.net };
  });
}

export function totals(deals: Deal[]) {
  let profit = D(0), swap = D(0), commission = D(0), lots = D(0), gain = D(0), loss = D(0);
  let trades = 0, wins = 0;
  for (const d of deals) {
    profit = profit.plus(d.profit);
    swap = swap.plus(d.swap);
    commission = commission.plus(d.commission);
    if (d.entry !== "OUT") continue;
    trades++;
    lots = lots.plus(d.volume);
    if (D(d.profit).gt(0)) { wins++; gain = gain.plus(d.profit); }
    else loss = loss.plus(d.profit);
  }
  return {
    trades, lots: lots.toFixed(2), profit: profit.toFixed(2), swap: swap.toFixed(2), commission: commission.toFixed(2),
    net: profit.plus(swap).minus(commission).toFixed(2), gain: gain.toFixed(2), loss: loss.toFixed(2),
    winRate: trades ? `${D(wins).div(trades).times(100).toFixed(1)}%` : "—",
  };
}

/** CSV with a header row. Text that a spreadsheet would run as a formula is defused with a quote mark. */
export function toCsv(head: string[], rows: (string | number | null)[][]): string {
  const cell = (v: string | number | null) => {
    let s = v === null ? "" : String(v);
    if (/^[=+\-@\t\r]/.test(s) && !isNum(s)) s = `'${s}`;
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return [head, ...rows].map((r) => r.map(cell).join(",")).join("\r\n") + "\r\n";
}
